"""Colors and typography for the desktop workbench."""

import tkinter as tk
from tkinter import font, ttk

INK = "#182b40"
MUTED = "#4e6173"
PAPER = "#fbfaf7"
SIDE = "#e9eff2"
ACCENT = "#925019"
GOLD = "#efba77"


def configure(root: tk.Tk) -> None:
    """Style workbench widgets using the platform's default font families."""
    style = ttk.Style(root)
    style.theme_use("clam")
    family = font.nametofont("TkDefaultFont").actual("family")
    style.configure(".", background=PAPER, foreground=INK, font=(family, 10))
    style.configure("TButton", padding=(10, 5))
    style.configure("TMenubutton", padding=(9, 5))
    style.configure("TEntry", padding=4, fieldbackground="white")
    style.configure("Side.TFrame", background=SIDE)
    style.configure("Side.TLabel", background=SIDE, foreground=MUTED, font=(family, 10, "bold"))
    style.configure("Side.TCheckbutton", background=SIDE)
    style.configure("Hero.TFrame", background=INK)
    style.configure(
        "Hero.TButton",
        background="#30475d",
        foreground="white",
        bordercolor="#52677a",
        lightcolor="#30475d",
        darkcolor="#30475d",
        padding=(12, 6),
    )
    style.map(
        "Hero.TButton", background=[("active", "#425d75")], foreground=[("disabled", "#afbdc8"), ("!disabled", "white")]
    )
    style.configure("Brand.TLabel", background=INK, foreground="white", font=(family, 21, "bold"))
    style.configure("Subtitle.TLabel", background=INK, foreground="#d6e3eb", font=(family, 11))
    style.configure("Title.TLabel", font=(family, 18, "bold"), background=PAPER)
    style.configure("Section.TLabel", font=(family, 12, "bold"))
    style.configure("Detail.TLabel", foreground=MUTED)
    style.configure("State.TLabel", foreground=ACCENT, font=(family, 10, "bold"))
    style.configure("Primary.TButton", background=INK, foreground="white", padding=(14, 6))
    style.map(
        "Primary.TButton",
        background=[("disabled", SIDE), ("active", "#355575")],
        foreground=[("disabled", MUTED), ("!disabled", "white")],
    )
    style.configure("Treeview", rowheight=32, background="white", fieldbackground="white", foreground=INK)
    style.configure("Treeview.Heading", background=SIDE, foreground=INK, padding=(5, 6), font=(family, 10, "bold"))
    style.map("Treeview", background=[("selected", "#345675")], foreground=[("selected", "white")])


def key_mark(parent: tk.Misc) -> tk.Canvas:
    """Draw the small key emblem in the header at the current display scale."""
    unit = parent.winfo_fpixels("1p")
    canvas = tk.Canvas(parent, width=32 * unit, height=32 * unit, bg=INK, highlightthickness=0)
    canvas.create_oval(*(v * unit for v in (3, 3, 17, 17)), outline=GOLD, width=3 * unit)
    canvas.create_line(*(v * unit for v in (15, 15, 28, 28, 31, 25)), fill=GOLD, width=3 * unit)
    canvas.create_line(*(v * unit for v in (22, 22, 26, 18)), fill=GOLD, width=3 * unit)
    return canvas
