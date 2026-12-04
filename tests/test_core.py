"""Tests for the core modules. No display, model or PyTorch needed."""
import json
from pathlib import Path

import pytest

from app.core import config, manager, paths


@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    """Point Path.home() at a temp dir and start from an empty config, so the
    tests never read or create anything under the real ~/.pyforge."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(config.config, "_data", {})
    return home


# ── paths ────────────────────────────────────────────────────────────────────

def test_next_output_path_writes_into_the_outputs_directory(fake_home):
    first, second = paths.next_output_path(".png"), paths.next_output_path(".png")

    out_dir = fake_home / ".pyforge" / "outputs"
    assert out_dir.is_dir()
    assert first.parent == second.parent == out_dir
    assert first.suffix == second.suffix == ".png"
    assert first.name != second.name


# ── config ───────────────────────────────────────────────────────────────────

def test_config_roundtrip(tmp_path, fake_home):
    file = tmp_path / "config.json"
    saved = config.Config()
    saved._file = file
    saved.update(device="cuda", xformers=True, image_format="JPEG")

    # Only explicitly set keys are written; defaults are applied when read.
    assert json.loads(file.read_text()) == {"device": "cuda", "xformers": True, "image_format": "JPEG"}
    loaded = config.Config()
    loaded._file = file
    loaded._load()
    assert loaded.as_dict() == saved.as_dict()
    assert loaded.device == "cuda" and loaded.xformers is True and loaded.image_format == "JPEG"


def test_config_defaults_for_a_fresh_install():
    fresh = config.Config()
    fresh._data = {}

    assert fresh.device == "auto"
    assert fresh.xformers is False
    assert fresh.image_format == "PNG"
    assert fresh.theme == "dark"
    assert fresh.custom_font == ""


def test_unreadable_config_file_falls_back_to_defaults(tmp_path, fake_home):
    file = tmp_path / "config.json"
    file.write_text("{not json")
    broken = config.Config()
    broken._file = file
    broken._load()

    fresh = config.Config()
    fresh._data = {}
    assert broken.as_dict() == fresh.as_dict()


# ── model registry ───────────────────────────────────────────────────────────

def _install_model(models_dir, **meta):
    (models_dir / meta["model_id"]).mkdir()
    registry = models_dir / "registry.json"
    entries = json.loads(registry.read_text()) if registry.exists() else {}
    entries[meta["model_id"]] = meta
    registry.write_text(json.dumps(entries))


def test_model_lookup_uses_the_model_id_not_its_alias(fake_home):
    models_dir = config.config.models_dir
    _install_model(models_dir, model_id="sd15", repo_id="runwayml/stable-diffusion-v1-5",
                   alias="Pretty Name", type="SD1.5", size_gb=4.0)

    [model] = manager.list_models()
    assert model.model_id == "sd15"
    assert model.alias == "Pretty Name"

    assert manager.get_model_path("sd15") == models_dir / "sd15"
    with pytest.raises(FileNotFoundError):
        manager.get_model_path("Pretty Name")


def test_list_models_skips_entries_whose_directory_is_gone(fake_home):
    models_dir = config.config.models_dir
    _install_model(models_dir, model_id="sd15", repo_id="o/sd15", alias=None, type="SD1.5", size_gb=None)
    registry = models_dir / "registry.json"
    entries = json.loads(registry.read_text())
    entries["ghost"] = {"model_id": "ghost", "repo_id": "o/ghost", "alias": None,
                        "type": "unknown", "size_gb": None}
    registry.write_text(json.dumps(entries))

    assert [m.model_id for m in manager.list_models()] == ["sd15"]


@pytest.mark.parametrize("repo_id, family, sd15", [
    ("runwayml/stable-diffusion-v1-5", "SD1.5", True),
    ("stabilityai/stable-diffusion-xl-base-1.0", "SDXL", False),
    ("black-forest-labs/FLUX.1-dev", "Flux", False),
    ("lykon/dreamshaper-8", "unknown", True),
])
def test_model_family_comes_from_the_name_and_is_the_same_for_repo_and_model_id(repo_id, family, sd15):
    model_id = repo_id.replace("/", "--")                     # as download_model names the directory

    assert manager.detect_type(repo_id) == manager.detect_type(model_id) == family
    assert manager.supports_sd15_pipelines(repo_id) is manager.supports_sd15_pipelines(model_id) is sd15
