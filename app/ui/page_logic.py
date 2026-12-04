"""Headless logic behind the Inpainting and ControlNet pages.

The page classes own the Tk widgets. Everything here works on plain data and
PIL images, so it can be unit-tested without a display or PyTorch.
"""
from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass

from PIL import Image, ImageDraw

from ..core.manager import ModelInfo, supports_sd15_pipelines
from ..core.pipelines import generate_controlnet, generate_inpaint

NO_MODELS = "No models installed"
NO_SD15_MODELS = "No SD 1.5 model installed: inpainting and ControlNet need one"

CONTROLNET_TYPES = ("canny", "depth", "pose", "scribble", "segmentation", "normal map")


# ── Model selector ───────────────────────────────────────────────────────────

@dataclass
class ModelChoices:
    """Display labels for the model menu and the label -> model_id mapping."""
    labels: tuple[str, ...]
    model_ids: dict[str, str]

    def model_id_for(self, label: str) -> str | None:
        return self.model_ids.get(label)


def model_choices(models: list[ModelInfo]) -> ModelChoices:
    """Build menu labels from installed models, keeping model_id as the value.

    The label is only for display; the backend always receives model_id.
    Two models with the same alias get distinct labels instead of one
    silently overwriting the other.
    """
    labels: list[str] = []
    model_ids: dict[str, str] = {}
    for model in models:
        base = model.alias or model.repo_id or model.model_id
        label, n = base, 2
        while label in model_ids:
            label = f"{base} ({n})"
            n += 1
        labels.append(label)
        model_ids[label] = model.model_id
    return ModelChoices(tuple(labels), model_ids)


def sd15_choices(models: list[ModelInfo]) -> ModelChoices:
    """Menu for the inpaint/ControlNet pages: only models their SD 1.5
    pipelines can build, and a label that says so when everything installed is
    another family."""
    usable = [m for m in models if supports_sd15_pipelines(m.repo_id or m.model_id)]
    choices = model_choices(usable)
    if not choices.labels and models:
        return ModelChoices((NO_SD15_MODELS,), {})
    return choices


# ── Mask painting geometry ───────────────────────────────────────────────────

@dataclass(frozen=True)
class DisplayRect:
    """Where the source image is drawn on the canvas."""
    x0: float
    y0: float
    width: float
    height: float


def fit_rect(box_width: float, box_height: float,
             image_width: int, image_height: int) -> DisplayRect:
    """Largest rect with the image's aspect ratio that fits in the box, centred."""
    if image_width <= 0 or image_height <= 0:
        raise ValueError("image size must be positive")
    if box_width <= 0 or box_height <= 0:
        raise ValueError("box size must be positive")
    scale = min(box_width / image_width, box_height / image_height, 1.0)
    width, height = image_width * scale, image_height * scale
    return DisplayRect((box_width - width) / 2, (box_height - height) / 2, width, height)


def contains(rect: DisplayRect, x: float, y: float) -> bool:
    return rect.x0 <= x <= rect.x0 + rect.width and rect.y0 <= y <= rect.y0 + rect.height


def canvas_to_image(x: float, y: float, rect: DisplayRect,
                    image_width: int, image_height: int) -> tuple[float, float]:
    """Map a canvas position to source-image pixels (may fall outside the image)."""
    return ((x - rect.x0) * image_width / rect.width,
            (y - rect.y0) * image_height / rect.height)


def paint_stroke(mask: Image.Image, rect: DisplayRect,
                 points: list[tuple[float, float]], brush_radius: float) -> None:
    """Paint a stroke given in canvas coordinates into the source-resolution mask.

    `brush_radius` is measured on the canvas and scaled to source pixels.
    """
    inside = [(px, py) for px, py in points if contains(rect, px, py)]
    if not inside:
        return
    radius = brush_radius * mask.width / rect.width
    scaled = [canvas_to_image(px, py, rect, mask.width, mask.height) for px, py in inside]
    draw = ImageDraw.Draw(mask)
    for x, y in scaled:                       # round caps, also at the far end
        draw.ellipse([x - radius, y - radius, x + radius, y + radius], fill=255)
    if len(scaled) > 1:
        draw.line(scaled, fill=255, width=max(1, round(2 * radius)))


# ── Mask snapshot ────────────────────────────────────────────────────────────

def snapshot_mask(mask: Image.Image) -> str:
    """Write the mask to a unique temp file, so the worker sees an immutable copy.

    A fixed path such as /tmp/inpaint_mask.png is not portable to Windows and
    is shared between app instances and runs.
    """
    fd, path = tempfile.mkstemp(prefix="pyforge-inpaint-mask-", suffix=".png")
    try:
        with os.fdopen(fd, "wb") as handle:
            mask.save(handle, format="PNG")
    except BaseException:
        remove_snapshot(path)
        raise
    return path


def remove_snapshot(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


# ── Worker-thread calls ──────────────────────────────────────────────────────

@dataclass(frozen=True)
class InpaintRequest:
    model_id: str
    prompt: str
    input_image_path: str


def run_inpaint(request: InpaintRequest, mask_path: str, generate=generate_inpaint) -> list[str]:
    """Run inpainting against a mask snapshot; the snapshot is always removed."""
    try:
        return generate(
            model_id=request.model_id,
            prompt=request.prompt,
            input_image_path=request.input_image_path,
            mask_image_path=mask_path,
        )
    finally:
        remove_snapshot(mask_path)


@dataclass(frozen=True)
class ControlNetRequest:
    model_id: str
    prompt: str
    control_image_path: str
    controlnet_type: str


def run_controlnet(request: ControlNetRequest, generate=generate_controlnet) -> list[str]:
    """Run ControlNet generation; the backend silently falls back to Canny for an
    unknown type, so reject it here instead."""
    controlnet_type = request.controlnet_type.strip().lower()
    if controlnet_type not in CONTROLNET_TYPES:
        raise ValueError(f"Unsupported ControlNet type: {request.controlnet_type!r}")
    return generate(
        model_id=request.model_id,
        prompt=request.prompt,
        control_image_path=request.control_image_path,
        controlnet_type=controlnet_type,
    )


def call_and_report(work, on_success, on_error) -> None:
    """Run `work()` and hand its result, or the failure message, to a callback.

    The message is captured inside the except block: Python deletes the
    exception name when the block ends, so a callback that reads it later
    raises NameError and the UI never hears about the failure.
    """
    try:
        result = work()
    except Exception as exc:
        message = str(exc) or type(exc).__name__
        on_error(message)
        return
    on_success(result)
