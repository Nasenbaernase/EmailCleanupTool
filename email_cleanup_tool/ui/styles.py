"""Classic mail-client ttk styling."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk


COLORS = {
    "bg": "#f4f5f7",
    "toolbar": "#e8eaed",
    "pane": "#ffffff",
    "stripe": "#f3f6fa",
    "select": "#c5d8f0",
    "text": "#1f2328",
    "muted": "#5f6368",
    "accent": "#1a73e8",
    "danger": "#b3261e",
    "status": "#eceff1",
    "border": "#cfd4dc",
}


def apply_style(root: tk.Tk) -> ttk.Style:
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    root.configure(bg=COLORS["bg"])
    style.configure(".", font=("Segoe UI", 10), background=COLORS["bg"], foreground=COLORS["text"])
    style.configure("TFrame", background=COLORS["bg"])
    style.configure("Toolbar.TFrame", background=COLORS["toolbar"])
    style.configure("Status.TFrame", background=COLORS["status"])
    style.configure("TLabel", background=COLORS["bg"], foreground=COLORS["text"])
    style.configure("Toolbar.TLabel", background=COLORS["toolbar"], foreground=COLORS["text"])
    style.configure("Status.TLabel", background=COLORS["status"], foreground=COLORS["muted"])
    style.configure("Muted.TLabel", background=COLORS["bg"], foreground=COLORS["muted"])
    style.configure("Header.TLabel", background=COLORS["pane"], foreground=COLORS["text"], font=("Segoe UI", 12, "bold"))
    style.configure("Preview.TLabel", background=COLORS["pane"], foreground=COLORS["text"])
    style.configure("PreviewMuted.TLabel", background=COLORS["pane"], foreground=COLORS["muted"])
    style.configure("TButton", padding=(10, 4))
    style.configure("Danger.TButton", foreground=COLORS["danger"])
    style.configure("TEntry", padding=3)
    style.configure("TCombobox", padding=2)
    style.configure(
        "Treeview",
        background=COLORS["pane"],
        fieldbackground=COLORS["pane"],
        foreground=COLORS["text"],
        rowheight=24,
        borderwidth=0,
    )
    style.configure("Treeview.Heading", font=("Segoe UI", 9, "bold"), padding=4)
    style.map("Treeview", background=[("selected", COLORS["select"])], foreground=[("selected", COLORS["text"])])
    style.configure("TPanedwindow", background=COLORS["border"])
    style.configure("TLabelframe", background=COLORS["bg"])
    style.configure("TLabelframe.Label", background=COLORS["bg"], foreground=COLORS["muted"])
    style.configure(
        "Horizontal.TProgressbar",
        troughcolor=COLORS["status"],
        background=COLORS["accent"],
        bordercolor=COLORS["border"],
        lightcolor=COLORS["accent"],
        darkcolor=COLORS["accent"],
        thickness=12,
    )
    return style
