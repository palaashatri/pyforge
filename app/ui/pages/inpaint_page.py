"""Inpainting page.

Load an image, paint a mask, and regenerate the masked region.
"""
import logging
import threading
import customtkinter as ctk
from PIL import Image, ImageTk
from tkinter import filedialog

from ..theme import *
from ..components.image_gallery import ImageGallery
from ..page_logic import (
    NO_MODELS, ModelChoices, call_and_report, contains, fit_rect,
    paint_stroke, run_inpaint, sd15_choices, snapshot_mask, InpaintRequest,
)
from ...core.manager import list_models
from ...core.history import load_history, add_to_history

logger = logging.getLogger(__name__)

BRUSH_RADIUS = 12                 # canvas pixels
MASK_TINT = (255, 64, 64, 120)    # rgba laid over painted pixels


class InpaintPage(ctk.CTkFrame):
    def __init__(self, parent, show_toast=None, **kw):
        kw.setdefault("fg_color", BG)
        super().__init__(parent, **kw)
        self._toast = show_toast
        self._input_path = ""
        self._image = None            # source image, RGB
        self._mask = None             # source-resolution "L" mask: 255 = regenerate
        self._rect = None             # where the image is drawn on the canvas
        self._scaled = None           # (rect, RGBA image scaled to it); LANCZOS is the slow part
        self._choices = ModelChoices((), {})
        self._drawing = False
        self._photo_ref = None
        self._build()
        self._load_models()
        self._load_history()

    def _build(self):
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        # Left panel
        left = ctk.CTkScrollableFrame(self, width=320, fg_color=BG_PANEL, corner_radius=12,
                                      border_color=BORDER, border_width=1)
        left.grid(row=0, column=0, sticky="nsew", padx=(12, 6), pady=12)
        left.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(left, text="Inpainting", font=F_MD_B, text_color=TEXT).grid(
            row=0, column=0, padx=14, pady=(14, 8), sticky="w")

        # Model selector
        ctk.CTkLabel(left, text="Model (SD 1.5 only: Flux and SDXL cannot inpaint here)",
                     font=F_SM_B, text_color=TEXT_SEC).grid(row=1, column=0, padx=14, pady=(8, 2), sticky="w")
        self._model_var = ctk.StringVar()
        self._model_menu = ctk.CTkOptionMenu(left, variable=self._model_var, values=["Loading…"])
        self._model_menu.grid(row=2, column=0, padx=14, pady=(0, 8), sticky="ew")

        # Prompt
        ctk.CTkLabel(left, text="Prompt", font=F_SM_B, text_color=TEXT_SEC).grid(
            row=3, column=0, padx=14, pady=(8, 2), sticky="w")
        self._prompt = ctk.CTkTextbox(left, height=80, font=F_SM)
        self._prompt.grid(row=4, column=0, padx=14, pady=(0, 8), sticky="ew")

        # Image buttons
        buttons = ctk.CTkFrame(left, fg_color="transparent")
        buttons.grid(row=5, column=0, padx=14, pady=8, sticky="ew")
        buttons.grid_columnconfigure((0, 1), weight=1)
        self._load_btn = ctk.CTkButton(buttons, text="Load Image", command=self._load_image)
        self._load_btn.grid(row=0, column=0, padx=(0, 4), sticky="ew")
        self._clear_btn = ctk.CTkButton(buttons, text="Clear Mask", command=self._clear_mask,
                                         state="disabled")
        self._clear_btn.grid(row=0, column=1, padx=(4, 0), sticky="ew")

        # Generate
        self._gen_btn = ctk.CTkButton(left, text="Generate", command=self._generate,
                                      fg_color=ACCENT, hover_color=ACCENT_HOVER)
        self._gen_btn.grid(row=6, column=0, padx=14, pady=8, sticky="ew")

        # Right panel: canvas for drawing mask + gallery
        right = ctk.CTkFrame(self, fg_color=BG_PANEL, corner_radius=12,
                             border_color=BORDER, border_width=1)
        right.grid(row=0, column=1, sticky="nsew", padx=(6, 12), pady=12)
        right.grid_rowconfigure(0, weight=1)
        right.grid_rowconfigure(1, weight=1)
        right.grid_columnconfigure(0, weight=1)

        self._paint_canvas = ctk.CTkCanvas(right, bg="#1a1a1a", highlightthickness=0)
        self._paint_canvas.grid(row=0, column=0, sticky="nsew", padx=8, pady=8)
        # Not `_draw`/`_canvas`: those are CTkFrame's own internals.
        self._paint_canvas.bind("<Configure>", lambda _e: self._relayout())
        self._paint_canvas.bind("<ButtonPress-1>", self._on_press)
        self._paint_canvas.bind("<B1-Motion>", self._on_drag)
        self._paint_canvas.bind("<ButtonRelease-1>", self._on_release)

        self._gallery = ImageGallery(right, fg_color=BG_PANEL)
        self._gallery.grid(row=1, column=0, sticky="nsew", padx=8, pady=8)

        self._overlay = ctk.CTkLabel(right, text="Load an image, then paint over the area to regenerate",
                                     font=F_SM, text_color=TEXT_MUTED)
        self._overlay.grid(row=0, column=0, pady=20)

    def _warn(self, message: str):
        if self._toast:
            self._toast(message, "error")

    # ── Image and mask ────────────────────────────────────────────────────────

    def _load_image(self):
        path = filedialog.askopenfilename(filetypes=[("Images", "*.png *.jpg *.jpeg *.webp")])
        if not path:
            return
        try:
            image = Image.open(path).convert("RGB")
        except Exception as exc:
            self._warn(f"Could not open image: {exc}")
            return
        self._input_path = path
        self._image = image
        self._mask = Image.new("L", image.size, 0)
        self._scaled = None
        self._clear_btn.configure(state="normal")
        self._overlay.grid_remove()
        # A second image of the same size fits the same rect, and _relayout
        # only redraws when the rect changes: start from no rect.
        self._rect = None
        self._relayout()

    def _clear_mask(self):
        if self._mask is None:
            return
        self._mask = Image.new("L", self._image.size, 0)
        self._render()

    def _relayout(self):
        """Re-fit the image when the canvas changes size."""
        if self._image is None:
            return
        width, height = self._paint_canvas.winfo_width(), self._paint_canvas.winfo_height()
        if width <= 1 or height <= 1:
            return
        rect = fit_rect(width, height, *self._image.size)
        if rect != self._rect:
            self._rect = rect
            self._render()

    def _render(self):
        """Draw the image with a translucent tint over the painted mask."""
        self._paint_canvas.delete("all")
        rect = self._rect
        size = (max(1, round(rect.width)), max(1, round(rect.height)))
        shown = self._scaled_base(rect, size)
        tint = Image.new("RGBA", size, MASK_TINT[:3] + (0,))
        alpha = self._mask.resize(size, Image.NEAREST)
        tint.putalpha(alpha.point(lambda v: v * MASK_TINT[3] // 255))
        self._photo_ref = ImageTk.PhotoImage(Image.alpha_composite(shown, tint))
        self._paint_canvas.create_image(rect.x0, rect.y0, anchor="nw", image=self._photo_ref)

    def _scaled_base(self, rect, size):
        """The image scaled to the rect, built once per image and rect: this
        runs after every stroke, and the resize is the slow part."""
        if self._scaled is None or self._scaled[0] != rect:
            self._scaled = (rect, self._image.resize(size, Image.LANCZOS).convert("RGBA"))
        return self._scaled[1]

    def _on_press(self, event):
        if self._mask is None or not contains(self._rect, event.x, event.y):
            return
        self._drawing = True
        self._last = (event.x, event.y)
        paint_stroke(self._mask, self._rect, [self._last], BRUSH_RADIUS)
        self._draw_feedback(event.x, event.y)

    def _on_drag(self, event):
        if not self._drawing:
            return
        point = (event.x, event.y)
        paint_stroke(self._mask, self._rect, [self._last, point], BRUSH_RADIUS)
        self._last = point
        self._draw_feedback(event.x, event.y)

    def _draw_feedback(self, x, y):
        self._paint_canvas.create_oval(x - BRUSH_RADIUS, y - BRUSH_RADIUS, x + BRUSH_RADIUS, y + BRUSH_RADIUS,
                                 fill="red", outline="", stipple="gray50")

    def _on_release(self, _event):
        if not self._drawing:
            return
        self._drawing = False
        self._render()

    # ── Generate ──────────────────────────────────────────────────────────────

    def _generate(self):
        if self._image is None or self._mask is None:
            self._warn("Load an image and paint a mask first")
            return
        if self._mask.getbbox() is None:
            self._warn("Paint over the area to regenerate first")
            return
        model_id = self._choices.model_id_for(self._model_var.get())
        if not model_id:
            self._warn("Download a model from the Models page first.")
            return

        # Everything the worker needs is read here, on the UI thread.
        request = InpaintRequest(
            model_id=model_id,
            prompt=self._prompt.get("1.0", "end").strip(),
            input_image_path=self._input_path,
        )
        try:
            mask_path = snapshot_mask(self._mask)
        except OSError as exc:
            self._warn(f"Could not save the mask: {exc}")
            return
        self._gen_btn.configure(state="disabled", text="Generating…")

        def _run():
            call_and_report(
                lambda: run_inpaint(request, mask_path),
                lambda paths: self.after(0, lambda: self._on_success(paths)),
                lambda message: self.after(0, lambda: self._on_error(message)),
            )

        threading.Thread(target=_run, daemon=True).start()

    def _on_success(self, paths):
        self._gen_btn.configure(state="normal", text="Generate")
        for p in paths:
            self._gallery.append_image(p)
        threading.Thread(target=add_to_history, args=(paths, "inpaint"), daemon=True).start()

    def _on_error(self, msg):
        self._gen_btn.configure(state="normal", text="Generate")
        self._warn(msg)

    # ── Models and history ────────────────────────────────────────────────────

    def _load_models(self):
        def _run():
            try:
                choices = sd15_choices(list_models())
            except Exception as exc:
                message = str(exc) or type(exc).__name__
                self.after(0, lambda: self._on_models_error(message))
                return
            self.after(0, lambda: self._set_models(choices))
        threading.Thread(target=_run, daemon=True).start()

    def _set_models(self, choices):
        self._choices = choices
        values = list(choices.labels) or [NO_MODELS]
        self._model_menu.configure(values=values)
        self._model_var.set(values[0])

    def _on_models_error(self, message):
        self._set_models(ModelChoices((), {}))
        self._warn(f"Could not list models: {message}")

    def _load_history(self):
        def _run():
            try:
                paths = [h["path"] for h in load_history() if h.get("page") == "inpaint"]
                self.after(0, lambda: self._gallery.set_images(paths))
            except Exception:
                logger.exception("Could not load the inpaint history")
        threading.Thread(target=_run, daemon=True).start()
