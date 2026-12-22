"""The window that asks you before the AI quality check throws a picture away."""
from __future__ import annotations

from pathlib import Path

import customtkinter as ctk
from PIL import Image


class ConfirmRejectDialog(ctk.CTkToplevel):
    """Shows the picture and the AI's reason. "Keep it" uses the picture anyway; "Reject" does what the AI said.
    ``request`` comes from the batch runner: product, what, image (path or PIL image), reason, done (Event)."""

    def __init__(self, master, request: dict):
        super().__init__(master)
        self.request = request
        self.title("AI quality check - your decision")
        self.resizable(False, False)
        self.protocol("WM_DELETE_WINDOW", self.reject)   # closing the window = follow the AI

        what = request.get("what", "picture")
        ctk.CTkLabel(self, text=f"{request.get('product', '')}: the AI wants to reject the {what}",
                     font=ctk.CTkFont(size=17, weight="bold"), wraplength=560, justify="left").pack(
            anchor="w", padx=18, pady=(16, 6))
        reason = request.get("reason") or "no reason given"
        ctk.CTkLabel(self, text=f"AI says: {reason}", wraplength=560, justify="left", text_color="#F0B44C").pack(
            anchor="w", padx=18, pady=(0, 10))

        try:
            img = request.get("image")
            pic = img.copy() if isinstance(img, Image.Image) else Image.open(Path(img))
            pic = pic.convert("RGB")
            pic.thumbnail((560, 560))
            self._photo = ctk.CTkImage(light_image=pic, dark_image=pic, size=pic.size)
            ctk.CTkLabel(self, image=self._photo, text="").pack(padx=18, pady=4)
        except Exception as exc:
            ctk.CTkLabel(self, text=f"(picture could not be shown: {exc})").pack(padx=18, pady=4)

        self.follow_var = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(self, text="Don't ask again in this batch (let the AI decide)",
                        variable=self.follow_var).pack(anchor="w", padx=18, pady=(10, 4))
        row = ctk.CTkFrame(self, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=(6, 16))
        ctk.CTkButton(row, text="Keep it - use this picture", fg_color="#2E7D32", hover_color="#1B5E20",
                      command=self.keep).pack(side="left", expand=True, fill="x", padx=(0, 6))
        ctk.CTkButton(row, text="Reject (AI is right)", fg_color="#B71C1C", hover_color="#7F0000",
                      command=self.reject).pack(side="left", expand=True, fill="x", padx=(6, 0))

        self.after(50, self._show)

    def _show(self) -> None:
        try:
            self.lift()
            self.focus_force()
            self.grab_set()
        except Exception:
            pass

    def _answer(self, keep: bool) -> None:
        self.request["keep"] = keep
        self.request["follow_ai"] = bool(self.follow_var.get())
        done = self.request.get("done")
        try:
            self.grab_release()
        except Exception:
            pass
        self.destroy()
        if done is not None:
            done.set()

    def keep(self) -> None:
        self._answer(True)

    def reject(self) -> None:
        self._answer(False)
