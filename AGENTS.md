# AGENTS.md — PyForge Studio

PyForge Studio is a single-process Python desktop app for local image generation: a customtkinter (CTk) UI over Hugging Face `diffusers`, with a built-in Hugging Face model browser/downloader. No server, no HTTP between UI and backend, no subprocesses.

(This file replaces the old `CLAUDE.md`; Claude Code, Codex and Cursor all read `AGENTS.md`.)

## Current state (2026-12-04)

What the UI actually exposes:

| Page | Backend call | State |
|---|---|---|
| Text to Image | `generate_txt2img()` | Works for SD 1.5 and SDXL checkpoints. Checkpoints whose model ID contains `flux` load through `FluxPipeline` (own loader, `_load_flux`); unverified |
| Image to Image (+ upscale) | `generate_img2img()`, `generate_upscale()` | Works; upscale uses Real-ESRGAN if installed, else latent fallback |
| Inpainting | `generate_inpaint()` | Page wired: the image is drawn on the canvas, the brush maps onto source pixels, the mask is snapshotted before the worker starts. SD 1.5 models only: the menu hides Flux/SDXL and the backend refuses them before loading. Not yet run against a real model |
| ControlNet | `generate_controlnet()` | Page wired. The backend does no preprocessing, so the user supplies the control map for the chosen type. SD 1.5 models only (same filter and backend guard). Not yet run against a real model |
| Models | `list_models()`, `download_model()`, `delete_model()`, `fetch_model_size()` | Works |
| Settings | `config.update()` | Works |

Tests and CI exist: `pytest` covers `core/` (paths, config, registry), the headless
page logic in `app/ui/page_logic.py`, and pipeline dispatch with stand-in
torch/diffusers; GitHub Actions runs it on every push. No test loads a model or
runs a generation. PyInstaller specs exist in
`packaging/{windows,macos,linux}/pyforge.spec` but no packaged build has been
verified.

## Commands

Python 3.10+.

```bash
bash setup.sh            # macOS/Linux: creates .venv, installs deps, writes run_pyforge.sh
bash setup_linux.sh      # Linux: also checks python3-tk and picks CPU/CUDA/ARM64 torch
.\setup.ps1              # Windows (then PyForgeStudio.bat)
bash run_pyforge.sh      # or: .venv/bin/python run.py

# manual
pip install -r app/requirements.txt -r app/requirements-dev.txt   # the dev file adds pytest and huggingface_hub
pip install torch torchvision --index-url https://download.pytorch.org/whl/cu121   # pick your CUDA/CPU build
pip install diffusers transformers huggingface_hub accelerate                       # optional: xformers realesrgan basicsr
python -m pytest tests/ -q                 # headless unit tests, no model or PyTorch needed
python run.py

python -m compileall -q app run.py        # byte-compile smoke check
```

The pages import Tk, so they are not imported by the test suite. After changing
a page, run the app through that page; `tests/test_page_widgets.py` only guards
against the page overriding `CTkFrame` internals.

## Layout

```text
run.py                    entry point (DPI awareness, custom font preload)
app/main.py
app/core/                 all AI/data logic — must not import from app/ui
  pipelines.py            lazy-loaded, cached diffusers pipelines (txt2img, img2img, inpaint, upscale, controlnet)
  manager.py              HF catalogue/download/registry, list/delete, size lookup
  config.py, paths.py, history.py, fonts.py
app/ui/                   CTk window, sidebar, topbar, theme, components/, pages/
  page_logic.py           headless logic behind the Inpainting/ControlNet pages: model choices
                          (SD 1.5 only), mask geometry, mask snapshots, worker calls. Keep it free of Tk imports
  pages/                  one CTkFrame subclass per page; widgets only
tests/                    pytest suite (headless)
packaging/                PyInstaller specs and per-OS notes
```

Data: models in `%LOCALAPPDATA%\PyForge\models` / `~/Library/Application Support/PyForge/models` / `~/.local/share/pyforge/models`; outputs, `config.json` and `history.json` in `~/.pyforge/`.

## Rules

1. Never reintroduce HTTP servers or subprocess backends; UI calls `app/core` directly.
2. `app/core/*.py` must not import from `app/ui/`.
3. All blocking work (model load, generation, downloads) runs in `threading.Thread(daemon=True)`; results go back to Tk with `widget.after(0, callback)`. Never touch widgets from a worker thread.
4. UI colour constants are `(light, dark)` tuples (only the ACCENT constants are single strings).
5. README and this file list only features a user can reach in the UI today. A backend function without a page is not a feature.
6. Don't commit models, outputs, `.venv/` or `__pycache__/`.
7. Pages subclass `CTkFrame`. Never define a method or `self._name` attribute that the parent already uses (`_draw`, `_canvas`, …): the page then fails to build or paints wrongly. `tests/test_page_widgets.py` checks every page against the installed `CTkFrame` source.
8. Read everything a worker thread needs (model id, prompt, paths, selected type) on the UI thread and pass it as plain data; capture an error message inside its `except` block before handing it to `after()`.

## Suggested next tasks

1. Run Inpainting, ControlNet and Flux against real models on real hardware and fix what surfaces.
2. Add a cancel button: thread a `threading.Event` through `pipelines.py` (diffusers step callback).
3. Add `ruff check` to CI. ruff's default rules currently report about 100 findings (blind `except`, import order, `Optional` annotations), so clean those up first.
4. Verify the PyInstaller specs on each OS before calling packaging done.
5. Offer inpainting and ControlNet for SDXL (`StableDiffusionXLInpaintPipeline`, `StableDiffusionXLControlNetPipeline`). Both pages are SD 1.5 only today.

## Git workflow

Never push to `main`; branch, run the app through the pages you touched, and open a PR saying what you tested on which OS/GPU.

## Background

The project started as a Qt/QML/C++ frontend with a FastAPI backend; that was deleted in favour of one Python process (milestone M7). Don't bring it back.
