"""ControlNet page.

Generate images guided by a control image (Canny, Depth, Pose, etc.).
"""
import logging
import os
import threading
import customtkinter as ctk
from tkinter import filedialog

from ..theme import *
from ..components.image_gallery import ImageGallery
from ..page_logic import (
    CONTROLNET_TYPES, NO_MODELS, ModelChoices, call_and_report,
    run_controlnet, sd15_choices, ControlNetRequest,
)
from ...core.manager import list_models
from ...core.history import load_history, add_to_history

logger = logging.getLogger(__name__)


class ControlNetPage(ctk.CTkFrame):
    def __init__(self, parent, show_toast=None, **kw):
        kw.setdefault("fg_color", BG)
        super().__init__(parent, **kw)
        self._toast = show_toast
        self._control_path = ""
        self._choices = ModelChoices((), {})
        self._build()
        self._load_models()
        self._load_history()

    def _build(self):
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        left = ctk.CTkScrollableFrame(self, width=320, fg_color=BG_PANEL, corner_radius=12,
                                      border_color=BORDER, border_width=1)
        left.grid(row=0, column=0, sticky="nsew", padx=(12, 6), pady=12)
        left.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(left, text="ControlNet", font=F_MD_B, text_color=TEXT).grid(
            row=0, column=0, padx=14, pady=(14, 8), sticky="w")

        ctk.CTkLabel(left, text="Model (SD 1.5 only: Flux and SDXL have no ControlNet here)",
                     font=F_SM_B, text_color=TEXT_SEC).grid(row=1, column=0, padx=14, pady=(8, 2), sticky="w")
        self._model_var = ctk.StringVar()
        self._model_menu = ctk.CTkOptionMenu(left, variable=self._model_var, values=["Loading…"])
        self._model_menu.grid(row=2, column=0, padx=14, pady=(0, 8), sticky="ew")

        ctk.CTkLabel(left, text="Control type", font=F_SM_B, text_color=TEXT_SEC).grid(
            row=3, column=0, padx=14, pady=(8, 2), sticky="w")
        self._type_var = ctk.StringVar(value=CONTROLNET_TYPES[0])
        self._type_menu = ctk.CTkOptionMenu(left, variable=self._type_var, values=list(CONTROLNET_TYPES))
        self._type_menu.grid(row=4, column=0, padx=14, pady=(0, 8), sticky="ew")

        ctk.CTkLabel(left, text="Prompt", font=F_SM_B, text_color=TEXT_SEC).grid(
            row=5, column=0, padx=14, pady=(8, 2), sticky="w")
        self._prompt = ctk.CTkTextbox(left, height=80, font=F_SM)
        self._prompt.grid(row=6, column=0, padx=14, pady=(0, 8), sticky="ew")

        # generate_controlnet() passes the file straight to the ControlNet, so the
        # user has to bring the ready-made map for the selected type.
        ctk.CTkLabel(
            left,
            text=("Load a preprocessed control image for the selected type (edge map, "
                  "depth map, pose skeleton…). PyForge does not extract it: a regular "
                  "photo is used as-is."),
            font=F_SM, text_color=TEXT_MUTED, justify="left", wraplength=270,
        ).grid(row=7, column=0, padx=14, pady=(0, 4), sticky="w")
        ctk.CTkButton(left, text="Load Control Image", command=self._load_control).grid(
            row=8, column=0, padx=14, pady=4, sticky="ew")

        self._gen_btn = ctk.CTkButton(left, text="Generate", command=self._generate,
                                      fg_color=ACCENT, hover_color=ACCENT_HOVER)
        self._gen_btn.grid(row=9, column=0, padx=14, pady=8, sticky="ew")

        right = ctk.CTkFrame(self, fg_color=BG_PANEL, corner_radius=12,
                             border_color=BORDER, border_width=1)
        right.grid(row=0, column=1, sticky="nsew", padx=(6, 12), pady=12)
        right.grid_rowconfigure(0, weight=1)
        right.grid_columnconfigure(0, weight=1)

        self._gallery = ImageGallery(right, fg_color=BG_PANEL)
        self._gallery.grid(row=0, column=0, sticky="nsew", padx=8, pady=8)

        self._status = ctk.CTkLabel(right, text="Load a control image", font=F_SM, text_color=TEXT_MUTED)
        self._status.grid(row=1, column=0, pady=8)

    def _warn(self, message: str):
        if self._toast:
            self._toast(message, "error")

    def _load_control(self):
        path = filedialog.askopenfilename(filetypes=[("Images", "*.png *.jpg *.jpeg *.webp")])
        if path:
            self._control_path = path
            self._status.configure(text=f"Control: {os.path.basename(path)}")

    def _generate(self):
        if not self._control_path:
            self._warn("Load a control image first")
            return
        model_id = self._choices.model_id_for(self._model_var.get())
        if not model_id:
            self._warn("Download a model from the Models page first.")
            return

        # Everything the worker needs is read here, on the UI thread.
        request = ControlNetRequest(
            model_id=model_id,
            prompt=self._prompt.get("1.0", "end").strip(),
            control_image_path=self._control_path,
            controlnet_type=self._type_var.get(),
        )
        self._gen_btn.configure(state="disabled", text="Generating…")

        def _run():
            call_and_report(
                lambda: run_controlnet(request),
                lambda paths: self.after(0, lambda: self._on_success(paths)),
                lambda message: self.after(0, lambda: self._on_error(message)),
            )

        threading.Thread(target=_run, daemon=True).start()

    def _on_success(self, paths):
        self._gen_btn.configure(state="normal", text="Generate")
        for p in paths:
            self._gallery.append_image(p)
        threading.Thread(target=add_to_history, args=(paths, "controlnet"), daemon=True).start()

    def _on_error(self, msg):
        self._gen_btn.configure(state="normal", text="Generate")
        self._warn(msg)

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
                paths = [h["path"] for h in load_history() if h.get("page") == "controlnet"]
                self.after(0, lambda: self._gallery.set_images(paths))
            except Exception:
                logger.exception("Could not load the ControlNet history")
        threading.Thread(target=_run, daemon=True).start()
