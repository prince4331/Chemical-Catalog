"""Small UI helpers shared by the tabs."""
from __future__ import annotations

import os
import platform
import subprocess
from pathlib import Path
from tkinter import colorchooser, filedialog

import customtkinter as ctk


def section_label(parent, text: str, row: int, column: int = 0, columnspan: int = 3, pady=(16, 6)):
    lbl = ctk.CTkLabel(parent, text=text, font=ctk.CTkFont(size=16, weight="bold"), anchor="w")
    lbl.grid(row=row, column=column, columnspan=columnspan, sticky="w", padx=12, pady=pady)
    return lbl


def entry_row(parent, row: int, label: str, var: ctk.StringVar, *, show: str | None = None,
              width: int = 360, placeholder: str = "", column: int = 0) -> ctk.CTkEntry:
    ctk.CTkLabel(parent, text=label, anchor="w").grid(row=row, column=column, sticky="w", padx=12, pady=4)
    e = ctk.CTkEntry(parent, textvariable=var, width=width, show=show or "", placeholder_text=placeholder)
    e.grid(row=row, column=column + 1, sticky="we", padx=12, pady=4)
    return e


def option_row(parent, row: int, label: str, var: ctk.StringVar, values: list[str], command=None,
               column: int = 0) -> ctk.CTkOptionMenu:
    ctk.CTkLabel(parent, text=label, anchor="w").grid(row=row, column=column, sticky="w", padx=12, pady=4)
    m = ctk.CTkOptionMenu(parent, variable=var, values=values, command=command)
    m.grid(row=row, column=column + 1, sticky="w", padx=12, pady=4)
    return m


def file_row(parent, row: int, label: str, var: ctk.StringVar, filetypes, column: int = 0,
             folder: bool = False) -> None:
    ctk.CTkLabel(parent, text=label, anchor="w").grid(row=row, column=column, sticky="w", padx=12, pady=4)
    ctk.CTkEntry(parent, textvariable=var, width=360).grid(row=row, column=column + 1, sticky="we", padx=12, pady=4)

    def pick():
        path = filedialog.askdirectory() if folder else filedialog.askopenfilename(filetypes=filetypes)
        if path:
            var.set(path)

    ctk.CTkButton(parent, text="Browse…", width=90, command=pick).grid(row=row, column=column + 2, padx=6, pady=4)


def color_row(parent, row: int, label: str, var: ctk.StringVar, column: int = 0) -> None:
    ctk.CTkLabel(parent, text=label, anchor="w").grid(row=row, column=column, sticky="w", padx=12, pady=4)
    frame = ctk.CTkFrame(parent, fg_color="transparent")
    frame.grid(row=row, column=column + 1, sticky="w", padx=12, pady=4)
    entry = ctk.CTkEntry(frame, textvariable=var, width=110)
    entry.pack(side="left")
    swatch = ctk.CTkButton(frame, text="", width=36, height=28, fg_color=var.get() or "#000000",
                           hover=False, corner_radius=6)
    swatch.pack(side="left", padx=8)

    def refresh(*_):
        val = var.get()
        if len(val) in (4, 7) and val.startswith("#"):
            try:
                swatch.configure(fg_color=val)
            except Exception:
                pass

    def pick():
        res = colorchooser.askcolor(color=var.get() or "#000000")
        if res and res[1]:
            var.set(res[1].upper())

    var.trace_add("write", refresh)
    ctk.CTkButton(frame, text="Pick…", width=70, command=pick).pack(side="left")


def textbox_row(parent, row: int, label: str, text: str, height: int = 120, column: int = 0) -> ctk.CTkTextbox:
    ctk.CTkLabel(parent, text=label, anchor="nw").grid(row=row, column=column, sticky="nw", padx=12, pady=4)
    tb = ctk.CTkTextbox(parent, height=height, width=520, font=ctk.CTkFont(family="Courier", size=12))
    tb.grid(row=row, column=column + 1, columnspan=2, sticky="we", padx=12, pady=4)
    tb.insert("1.0", text)
    return tb


def open_path(path: str | Path) -> None:
    p = str(path)
    if not p or not os.path.exists(p):
        return
    system = platform.system()
    if system == "Windows":
        os.startfile(p)  # type: ignore[attr-defined]
    elif system == "Darwin":
        subprocess.Popen(["open", p])
    else:
        subprocess.Popen(["xdg-open", p])
