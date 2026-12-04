"""Tests for pipeline loading and generation with stand-in torch / diffusers.

No model, GPU or PyTorch is needed: fake modules record what the loaders build
and what the pipelines are called with.
"""
import sys
import types
from pathlib import Path

import pytest
from PIL import Image

from app.core import config, manager, pipelines

PIPELINE_NAMES = (
    "FluxPipeline", "StableDiffusionPipeline", "StableDiffusionXLPipeline",
    "StableDiffusionInpaintPipeline", "StableDiffusionImg2ImgPipeline",
    "StableDiffusionXLImg2ImgPipeline", "StableDiffusionControlNetPipeline",
)


class FakePipe:
    def __init__(self, calls, name):
        self._calls, self._name = calls, name

    def to(self, device):
        self._calls.append(("to", self._name, device))
        return self

    def enable_attention_slicing(self):
        self._calls.append(("slice", self._name))

    def enable_xformers_memory_efficient_attention(self):
        self._calls.append(("xformers", self._name))

    def __call__(self, **kwargs):
        self._calls.append(("run", self._name, kwargs))
        return types.SimpleNamespace(images=[Image.new("RGB", (8, 8))])


def _pipeline(calls, name, fail=False):
    class FakePipeline:
        @classmethod
        def from_pretrained(cls, path, **kwargs):
            if fail:
                raise OSError(f"{name} cannot load {path}")
            calls.append(("load", name, path, kwargs))
            return FakePipe(calls, name)
    return FakePipeline


def _loaded(calls):
    return [c[1] for c in calls if c[0] == "load"]


@pytest.fixture
def fake_ai(monkeypatch):
    calls = []
    torch = types.ModuleType("torch")
    torch.bfloat16, torch.float16, torch.float32 = "bfloat16", "float16", "float32"
    torch.cuda = types.SimpleNamespace(is_bf16_supported=lambda: True)
    torch.Generator = lambda device=None: types.SimpleNamespace(manual_seed=lambda seed: None)

    diffusers = types.ModuleType("diffusers")
    for name in PIPELINE_NAMES:
        setattr(diffusers, name, _pipeline(calls, name))
    diffusers.ControlNetModel = _pipeline(calls, "ControlNetModel")

    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(sys.modules, "diffusers", diffusers)
    monkeypatch.setattr(pipelines, "_cache", {})
    monkeypatch.setattr(pipelines, "_device", lambda: "cpu")
    monkeypatch.setattr(pipelines, "get_model_path", lambda model_id: Path("/models") / model_id)
    monkeypatch.setattr(config.config, "_data", {})
    return types.SimpleNamespace(calls=calls, torch=torch, diffusers=diffusers)


@pytest.fixture
def images(tmp_path):
    source, mask = tmp_path / "in.png", tmp_path / "mask.png"
    Image.new("RGB", (16, 16), "white").save(source)
    Image.new("L", (16, 16), 255).save(mask)
    return source, mask


# ── Flux loader ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("model_id", ["flux-dev", "FLUX.1-schnell", "black-forest-labs/Flux-Quick"])
def test_flux_model_is_loaded_by_its_own_loader(fake_ai, model_id):
    pipe = pipelines._load_txt2img(model_id)

    assert _loaded(fake_ai.calls) == ["FluxPipeline"]
    _, _, path, kwargs = fake_ai.calls[0]
    assert path == str(Path("/models") / model_id)
    assert kwargs == {"torch_dtype": "float32"}                     # no CUDA device
    assert ("to", "FluxPipeline", "cpu") in fake_ai.calls
    # Flux does not take the SD 1.5 / SDXL tweaks.
    assert not [c for c in fake_ai.calls if c[0] in ("slice", "xformers")]
    assert pipelines._load_txt2img(model_id) is pipe                # cached
    assert len(_loaded(fake_ai.calls)) == 1


def test_flux_uses_bfloat16_on_a_cuda_device_that_supports_it(fake_ai, monkeypatch):
    monkeypatch.setattr(pipelines, "_device", lambda: "cuda")

    pipelines._load_txt2img("flux-dev")

    assert fake_ai.calls[0][3] == {"torch_dtype": "bfloat16"}


def test_flux_stays_in_float32_on_cuda_without_bfloat16_support(fake_ai, monkeypatch):
    monkeypatch.setattr(pipelines, "_device", lambda: "cuda")
    fake_ai.torch.cuda.is_bf16_supported = lambda: False

    pipelines._load_txt2img("flux-dev")

    assert fake_ai.calls[0][3] == {"torch_dtype": "float32"}


def test_sd_models_are_not_sent_to_the_flux_loader(fake_ai):
    pipelines._load_txt2img("sd15")

    assert _loaded(fake_ai.calls) == ["StableDiffusionXLPipeline"]
    assert ("slice", "StableDiffusionXLPipeline") in fake_ai.calls


def test_sd_falls_back_to_sd15_when_xl_cannot_load_the_checkpoint(fake_ai, monkeypatch):
    monkeypatch.setattr(fake_ai.diffusers, "StableDiffusionXLPipeline",
                        _pipeline(fake_ai.calls, "StableDiffusionXLPipeline", fail=True))

    pipelines._load_txt2img("sd15")

    assert _loaded(fake_ai.calls) == ["StableDiffusionPipeline"]


@pytest.mark.parametrize("loader", [pipelines._load_txt2img, pipelines._load_img2img, pipelines._load_inpaint])
def test_unknown_model_is_reported_before_any_pipeline_is_built(fake_ai, monkeypatch, tmp_path, loader):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(pipelines, "get_model_path", manager.get_model_path)

    with pytest.raises(FileNotFoundError, match="no-such-model"):
        loader("no-such-model")
    assert fake_ai.calls == []


# ── generation calls ─────────────────────────────────────────────────────────

def test_generate_inpaint_requires_a_mask(fake_ai, images):
    source, _ = images

    with pytest.raises(ValueError, match="mask"):
        pipelines.generate_inpaint("sd15", "a cat", str(source))
    assert fake_ai.calls == []


def test_generate_inpaint_passes_the_image_and_mask_to_the_pipeline(fake_ai, monkeypatch, tmp_path, images):
    source, mask = images
    monkeypatch.setattr(Path, "home", lambda: tmp_path)             # outputs go to a temp home

    [output] = pipelines.generate_inpaint("sd15", "a cat", str(source), mask_image_path=str(mask))

    runs = [c for c in fake_ai.calls if c[0] == "run"]
    assert [c[1] for c in runs] == ["StableDiffusionInpaintPipeline"]
    kwargs = runs[0][2]
    assert kwargs["prompt"] == "a cat"
    assert kwargs["image"].size == (16, 16)
    assert kwargs["mask_image"].getextrema() == (255, 255)
    assert Path(output).is_file()


def test_generate_controlnet_loads_the_matching_controlnet(fake_ai, monkeypatch, tmp_path, images):
    source, _ = images
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    pipelines.generate_controlnet("sd15", "a cat", str(source), controlnet_type="depth")

    assert _loaded(fake_ai.calls) == ["ControlNetModel", "StableDiffusionControlNetPipeline"]
    assert fake_ai.calls[0][2] == "lllyasviel/sd-controlnet-depth"


@pytest.mark.parametrize("model_id", [
    "flux-dev", "black-forest-labs--FLUX.1-schnell",
    "stabilityai--stable-diffusion-xl-base-1.0", "sdxl-turbo",
])
def test_inpaint_refuses_flux_and_sdxl_before_loading_anything(fake_ai, images, model_id):
    source, mask = images

    with pytest.raises(ValueError, match="Inpainting needs an SD 1.5 model"):
        pipelines.generate_inpaint(model_id, "a cat", str(source), mask_image_path=str(mask))
    assert fake_ai.calls == []


@pytest.mark.parametrize("model_id", ["flux-dev", "stabilityai--stable-diffusion-xl-base-1.0"])
def test_controlnet_refuses_flux_and_sdxl_before_downloading_a_controlnet(fake_ai, images, model_id):
    source, _ = images

    with pytest.raises(ValueError, match="ControlNet needs an SD 1.5 model"):
        pipelines.generate_controlnet(model_id, "a cat", str(source))
    assert fake_ai.calls == []
