"""Batch Queue & Logs tab: one row per job with live status, plus the log console."""
from __future__ import annotations

from tkinter import messagebox

import customtkinter as ctk

from core.models import JobResult

from .widgets import open_path

STATUS_COLORS = {"queued": "gray60", "running": "#4FA3F7", "done": "#3CC47C", "partial": "#F5B041",
                 "failed": "#E74C3C", "cancelled": "gray50"}


class QueueTab:
    def __init__(self, app, parent: ctk.CTkFrame):
        self.app = app
        parent.grid_columnconfigure(0, weight=1)
        parent.grid_rowconfigure(1, weight=1)
        parent.grid_rowconfigure(3, weight=1)

        bar = ctk.CTkFrame(parent, fg_color="transparent")
        bar.grid(row=0, column=0, sticky="we", padx=8, pady=(8, 2))
        ctk.CTkLabel(bar, text="Batch queue", font=ctk.CTkFont(size=15, weight="bold")).pack(side="left", padx=4)
        ctk.CTkButton(bar, text="Open output folder", width=150,
                      command=lambda: open_path(self.app.settings.output_dir())).pack(side="right", padx=4)
        ctk.CTkButton(bar, text="Open Excel catalog", width=150, command=self.open_excel).pack(side="right", padx=4)
        ctk.CTkButton(bar, text="Clear finished", width=120, fg_color="gray30",
                      command=self.clear_finished).pack(side="right", padx=4)

        self.table = ctk.CTkScrollableFrame(parent, height=260)
        self.table.grid(row=1, column=0, sticky="nsew", padx=8, pady=4)
        for c, w in enumerate((3, 1, 1, 4, 0)):
            self.table.grid_columnconfigure(c, weight=w)
        for c, h in enumerate(("Product", "Status", "Step", "Result / errors", "")):
            ctk.CTkLabel(self.table, text=h, font=ctk.CTkFont(weight="bold"), anchor="w").grid(
                row=0, column=c, sticky="w", padx=6, pady=2)
        self.rows: dict[str, dict] = {}

        lbar = ctk.CTkFrame(parent, fg_color="transparent")
        lbar.grid(row=2, column=0, sticky="we", padx=8, pady=(8, 2))
        ctk.CTkLabel(lbar, text="Logs", font=ctk.CTkFont(size=15, weight="bold")).pack(side="left", padx=4)
        ctk.CTkButton(lbar, text="Clear log", width=90, fg_color="gray30", command=self.clear_log).pack(side="right", padx=4)
        ctk.CTkButton(lbar, text="Reset publish history", width=170, fg_color="gray30",
                      command=self.reset_ledger).pack(side="right", padx=4)
        self.log_box = ctk.CTkTextbox(parent, font=ctk.CTkFont(family="Courier", size=12))
        self.log_box.grid(row=3, column=0, sticky="nsew", padx=8, pady=(2, 8))
        self.log_box.configure(state="disabled")

    def update_job(self, job: JobResult):
        row = self.rows.get(job.job_id)
        if row is None:
            r = len(self.rows) + 1
            row = {
                "name": ctk.CTkLabel(self.table, text="", anchor="w"),
                "status": ctk.CTkLabel(self.table, text="", anchor="w"),
                "step": ctk.CTkLabel(self.table, text="", anchor="w"),
                "info": ctk.CTkLabel(self.table, text="", anchor="w", justify="left", wraplength=480),
                "open": ctk.CTkButton(self.table, text="Open", width=60, state="disabled"),
                "job": job,
            }
            for c, key in enumerate(("name", "status", "step", "info", "open")):
                row[key].grid(row=r, column=c, sticky="w", padx=6, pady=2)
            self.rows[job.job_id] = row
        row["job"] = job
        row["name"].configure(text=job.name)
        row["status"].configure(text=job.status, text_color=STATUS_COLORS.get(job.status, "white"))
        row["step"].configure(text=job.step)
        info = []
        if job.website_result:
            info.append(f"Web: {job.website_result}")
        if job.facebook_result:
            info.append(f"FB: {job.facebook_result}")
        if job.errors:
            info.append("⚠ " + " | ".join(e[:140] for e in job.errors[-2:]))
        row["info"].configure(text="\n".join(info))
        if job.output_dir:
            row["open"].configure(state="normal", command=lambda d=job.output_dir: open_path(d))

    def clear_finished(self):
        for jid, row in list(self.rows.items()):
            if row["job"].status in ("done", "partial", "failed", "cancelled"):
                for key in ("name", "status", "step", "info", "open"):
                    row[key].destroy()
                del self.rows[jid]

    def append_log(self, line: str):
        self.log_box.configure(state="normal")
        self.log_box.insert("end", line + "\n")
        if int(self.log_box.index("end-1c").split(".")[0]) > 3000:
            self.log_box.delete("1.0", "500.0")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def clear_log(self):
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        self.log_box.configure(state="disabled")

    def open_excel(self):
        path = self.app.settings.output_dir() / self.app.settings.get("excel", "file_name",
                                                                      default="product_catalog.xlsx")
        if path.exists():
            open_path(path)
        else:
            messagebox.showinfo("No catalog yet", "The Excel file is created after the first export.")

    def reset_ledger(self):
        if messagebox.askyesno("Reset publish history",
                               "Forget which products were already posted/uploaded?\n"
                               "Afterwards, re-running a product will publish it again."):
            from core.publishers import PublishLedger
            PublishLedger(self.app.settings.output_dir() / "publish_ledger.json").clear()
            self.app.log("Publish history cleared.")
