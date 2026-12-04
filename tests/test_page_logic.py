"""Tests for the headless logic behind the Inpainting and ControlNet pages.

Each test reproduces one of the defects reported in review of PR #4.
"""
import os
import tempfile
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from app.core.manager import ModelInfo
from app.ui.page_logic import (
    CONTROLNET_TYPES, NO_SD15_MODELS, ControlNetRequest, InpaintRequest, call_and_report,
    canvas_to_image, fit_rect, model_choices, paint_stroke, remove_snapshot, run_controlnet,
    run_inpaint, sd15_choices, snapshot_mask,
)


# ── model selector ───────────────────────────────────────────────────────────

def test_model_choices_label_by_alias_and_keep_the_model_id():
    models = [
        ModelInfo("sd15", "runwayml/stable-diffusion-v1-5", "SD 1.5", "SD1.5", 4.0),
        ModelInfo("sdxl", "stabilityai/stable-diffusion-xl-base-1.0", None, "SDXL", 6.9),
    ]

    choices = model_choices(models)

    assert choices.labels == ("SD 1.5", "stabilityai/stable-diffusion-xl-base-1.0")
    assert choices.model_id_for("SD 1.5") == "sd15"
    assert choices.model_id_for("stabilityai/stable-diffusion-xl-base-1.0") == "sdxl"
    assert choices.model_id_for("Loading…") is None


def test_model_choices_keep_duplicate_aliases_apart():
    models = [
        ModelInfo("a", "o/a", "Favourite", "SD1.5", 1.0),
        ModelInfo("b", "o/b", "Favourite", "SD1.5", 1.0),
    ]

    choices = model_choices(models)

    assert choices.labels == ("Favourite", "Favourite (2)")
    assert choices.model_id_for("Favourite (2)") == "b"


def test_model_choices_with_no_models_installed():
    assert model_choices([]).labels == ()


def test_inpaint_and_controlnet_only_offer_models_their_sd15_pipelines_can_build():
    models = [
        ModelInfo("sd15", "runwayml/stable-diffusion-v1-5", "SD 1.5", "SD1.5", 4.0),
        ModelInfo("sdxl", "stabilityai/stable-diffusion-xl-base-1.0", "SDXL", "SDXL", 6.9),
        ModelInfo("flux-dev", "black-forest-labs/FLUX.1-dev", "Flux", "Flux", 23.8),
        ModelInfo("lykon--dreamshaper-8", "lykon/dreamshaper-8", None, "unknown", 2.0),
    ]

    choices = sd15_choices(models)

    # Flux and SDXL need pipeline classes these pages do not have; a community
    # checkpoint typed "unknown" is usually SD 1.5 and stays selectable.
    assert choices.labels == ("SD 1.5", "lykon/dreamshaper-8")
    assert choices.model_id_for("lykon/dreamshaper-8") == "lykon--dreamshaper-8"


def test_inpaint_menu_says_why_it_is_empty_when_only_other_families_are_installed():
    only_sdxl = [ModelInfo("sdxl", "stabilityai/stable-diffusion-xl-base-1.0", "SDXL", "SDXL", 6.9)]

    choices = sd15_choices(only_sdxl)

    assert choices.labels == (NO_SD15_MODELS,)
    assert choices.model_id_for(NO_SD15_MODELS) is None      # nothing to generate with


def test_nothing_installed_keeps_the_plain_no_models_label():
    assert sd15_choices([]).labels == ()


# ── display geometry ─────────────────────────────────────────────────────────

def test_wide_image_is_letterboxed_and_keeps_its_aspect_ratio():
    rect = fit_rect(600, 400, 3000, 1000)

    assert (rect.x0, rect.y0, rect.width, rect.height) == (0, 100, 600, 200)


def test_tall_image_is_pillarboxed():
    rect = fit_rect(600, 400, 800, 1600)

    assert (rect.x0, rect.y0, rect.width, rect.height) == (200, 0, 200, 400)


def test_small_image_is_never_upscaled():
    rect = fit_rect(600, 400, 100, 50)

    assert (rect.x0, rect.y0, rect.width, rect.height) == (250, 175, 100, 50)


def test_canvas_corners_map_to_the_image_corners():
    rect = fit_rect(600, 400, 3000, 1000)

    assert canvas_to_image(rect.x0, rect.y0, rect, 3000, 1000) == (0, 0)
    assert canvas_to_image(rect.x0 + rect.width, rect.y0 + rect.height, rect, 3000, 1000) == (3000, 1000)
    assert canvas_to_image(300, 200, rect, 3000, 1000) == (1500, 500)


@pytest.mark.parametrize("size", [(0, 10), (10, 0)])
def test_fit_rect_rejects_empty_images(size):
    with pytest.raises(ValueError):
        fit_rect(600, 400, *size)


# ── brush -> mask mapping ────────────────────────────────────────────────────

def _centre(bbox):
    left, top, right, bottom = bbox
    return ((left + right) / 2, (top + bottom) / 2)


@pytest.mark.parametrize("image_size, rect, click, expected_centre", [
    ((3000, 1000), fit_rect(600, 400, 3000, 1000), (300, 200), (1500, 500)),   # wide, high-res
    ((800, 1600), fit_rect(600, 400, 800, 1600), (300, 200), (400, 800)),      # tall
    ((640, 480), fit_rect(640, 480, 640, 480), (160, 120), (160, 120)),        # 1:1
])
def test_click_paints_the_matching_source_pixel(image_size, rect, click, expected_centre):
    mask = Image.new("L", image_size, 0)

    paint_stroke(mask, rect, [click], brush_radius=10)

    assert _centre(mask.getbbox()) == pytest.approx(expected_centre, abs=1)


def test_brush_radius_scales_with_the_display_zoom():
    rect = fit_rect(600, 400, 3000, 1000)          # shown at 0.2x
    mask = Image.new("L", (3000, 1000), 0)

    paint_stroke(mask, rect, [(300, 200)], brush_radius=10)

    left, top, right, bottom = mask.getbbox()
    assert (right - left) / 2 == pytest.approx(10 / 0.2, abs=1)
    assert (bottom - top) / 2 == pytest.approx(10 / 0.2, abs=1)


def test_drag_paints_a_continuous_band_not_isolated_dots():
    rect = fit_rect(600, 400, 3000, 1000)
    mask = Image.new("L", (3000, 1000), 0)

    paint_stroke(mask, rect, [(300, 200), (450, 200)], brush_radius=10)

    left, top, right, bottom = mask.getbbox()
    # 1450..2250 is the band between the two points, plus the 50 px round cap on each end.
    assert (left, top, right, bottom) == pytest.approx((1450, 450, 2301, 551), abs=1)
    # The middle of the band is painted, so the regenerated area has no gaps.
    assert mask.getpixel((1850, 500)) == 255


def test_strokes_outside_the_image_are_ignored():
    rect = fit_rect(600, 400, 3000, 1000)          # the image occupies y 100..300
    mask = Image.new("L", (3000, 1000), 0)

    paint_stroke(mask, rect, [(300, 20)], brush_radius=10)
    paint_stroke(mask, rect, [(700, 200)], brush_radius=10)

    assert mask.getbbox() is None


# ── mask snapshot ────────────────────────────────────────────────────────────

def test_snapshot_goes_to_a_unique_file_in_the_system_temp_dir():
    first = snapshot_mask(Image.new("L", (8, 6), 0))
    second = snapshot_mask(Image.new("L", (8, 6), 255))
    try:
        assert first != second
        assert Path(first).parent == Path(tempfile.gettempdir())
        assert Path(first).name.startswith("pyforge-inpaint-mask-")
        assert Path(first).suffix == ".png"
        assert Image.open(first).convert("L").getextrema() == (0, 0)
        assert Image.open(second).convert("L").getextrema() == (255, 255)
    finally:
        remove_snapshot(first)
        remove_snapshot(second)
    assert not os.path.exists(first) and not os.path.exists(second)


def test_snapshot_does_not_change_when_the_mask_is_painted_afterwards():
    mask = Image.new("L", (32, 32), 0)
    path = snapshot_mask(mask)
    try:
        ImageDraw.Draw(mask).ellipse([8, 8, 24, 24], fill=255)

        assert mask.getbbox() is not None
        assert Image.open(path).convert("L").getextrema() == (0, 0)
    finally:
        remove_snapshot(path)


def test_failed_snapshot_leaves_no_file_behind():
    class BrokenMask:
        def save(self, *_args, **_kwargs):
            raise OSError("disk full")

    before = _snapshot_files()
    with pytest.raises(OSError):
        snapshot_mask(BrokenMask())
    assert _snapshot_files() == before


def _snapshot_files():
    return sorted(p.name for p in Path(tempfile.gettempdir()).glob("pyforge-inpaint-mask-*"))


# ── worker calls ─────────────────────────────────────────────────────────────

def _recording(result=None, error=None):
    calls = []

    def generate(**kwargs):
        calls.append(kwargs)
        if error is not None:
            raise error
        return result if result is not None else []

    return calls, generate


def test_run_inpaint_passes_the_model_id_and_removes_the_mask_snapshot():
    mask_path = snapshot_mask(Image.new("L", (4, 4), 255))
    calls, generate = _recording(result=["out.png"])
    request = InpaintRequest(model_id="sd15", prompt="a cat", input_image_path="in.png")

    assert run_inpaint(request, mask_path, generate) == ["out.png"]
    assert calls == [{"model_id": "sd15", "prompt": "a cat", "input_image_path": "in.png",
                      "mask_image_path": mask_path}]
    assert not os.path.exists(mask_path)


def test_run_inpaint_removes_the_mask_snapshot_when_generation_fails():
    mask_path = snapshot_mask(Image.new("L", (4, 4), 255))
    _, generate = _recording(error=RuntimeError("out of memory"))
    request = InpaintRequest(model_id="sd15", prompt="", input_image_path="in.png")

    with pytest.raises(RuntimeError, match="out of memory"):
        run_inpaint(request, mask_path, generate)
    assert not os.path.exists(mask_path)


def test_run_controlnet_passes_what_was_captured_on_the_ui_thread():
    calls, generate = _recording(result=["out.png"])
    request = ControlNetRequest(model_id="sd15", prompt="a cat", control_image_path="ctrl.png",
                                controlnet_type="Depth")

    assert run_controlnet(request, generate) == ["out.png"]
    assert calls == [{"model_id": "sd15", "prompt": "a cat", "control_image_path": "ctrl.png",
                      "controlnet_type": "depth"}]


@pytest.mark.parametrize("kind", CONTROLNET_TYPES)
def test_run_controlnet_accepts_every_type_offered_by_the_menu(kind):
    calls, generate = _recording()
    request = ControlNetRequest(model_id="m", prompt="", control_image_path="c.png", controlnet_type=kind)

    run_controlnet(request, generate)
    assert calls[0]["controlnet_type"] == kind


def test_run_controlnet_rejects_an_unknown_type_instead_of_falling_back_to_canny():
    calls, generate = _recording()
    request = ControlNetRequest(model_id="m", prompt="", control_image_path="c.png",
                                controlnet_type="canny-ish")

    with pytest.raises(ValueError, match="canny-ish"):
        run_controlnet(request, generate)
    assert calls == []


# ── error reporting ──────────────────────────────────────────────────────────

def test_call_and_report_hands_the_result_to_on_success():
    seen = []
    call_and_report(lambda: "result", seen.append, seen.append)
    assert seen == ["result"]


def test_call_and_report_captures_the_error_message_inside_the_except_block():
    seen = []
    call_and_report(lambda: (_ for _ in ()).throw(RuntimeError("model not found")),
                    seen.append, seen.append)
    assert seen == ["model not found"]


def test_call_and_report_names_the_exception_when_it_has_no_message():
    seen = []
    call_and_report(lambda: (_ for _ in ()).throw(ValueError()), seen.append, seen.append)
    assert seen == ["ValueError"]
