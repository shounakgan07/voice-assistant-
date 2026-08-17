"""The confirmation step, shown only when the corrector is unsure.

The rule this codebase repeats everywhere is that a wrong correction is worse
than no correction, and the corrector already encodes it: a match below the
confidence bar is applied but marked `confident=False`. The web app surfaces
those to the doctor before a note is built. Typing them silently into a
prescription field would throw that away at the last step.

So the desktop tool shows this window when, and only when, something was
flagged. A confident dictation goes straight into the field -- the point of a
system-wide tool is that it does not interrupt -- and an uncertain one asks
first. `DESKTOP_REVIEW=always` or `never` overrides the default either way.

tkinter because it is in the standard library. A review step that added a GUI
toolkit to the install would not survive contact with "lightweight".
"""

from __future__ import annotations

import logging
import tkinter as tk
from tkinter import ttk

log = logging.getLogger("desktop.review")


def confirm(text: str, corrections, target_title: str = "", warning: str | None = None) -> str | None:
    """Show the transcript for approval. Returns the final text, or None.

    Runs on the worker thread and owns its Tk root for the life of the call.
    Every tkinter call therefore happens on one thread, which is the only
    condition tkinter actually imposes.
    """
    result: dict[str, str | None] = {"text": None}

    root = tk.Tk()
    root.title("VG Vox - check before inserting")
    root.attributes("-topmost", True)
    root.configure(padx=14, pady=12)

    flagged = [c for c in corrections if not c.confident]
    heading = (
        f"{len(flagged)} correction{'s' if len(flagged) != 1 else ''} below the confidence bar"
        if flagged
        else "Check the transcript"
    )
    ttk.Label(root, text=heading, font=("Segoe UI", 11, "bold")).pack(anchor="w")
    if warning:
        ttk.Label(
            root, text=warning, foreground="#b00020", wraplength=560,
            font=("Segoe UI", 10, "bold"),
        ).pack(anchor="w", pady=(6, 0))
    if target_title:
        ttk.Label(root, text=f"Will be inserted into: {target_title}", foreground="#666").pack(anchor="w", pady=(0, 8))

    for c in flagged:
        row = f"  {c.original}  →  {c.corrected}    ({c.kind}, {c.score:.1f})"
        ttk.Label(root, text=row, foreground="#a4560a").pack(anchor="w")

    box = tk.Text(root, width=78, height=9, wrap="word", font=("Segoe UI", 11))
    box.insert("1.0", text)
    box.pack(fill="both", expand=True, pady=(10, 8))
    box.focus_set()

    def accept(_event=None):
        result["text"] = box.get("1.0", "end-1c")
        root.destroy()

    def discard(_event=None):
        result["text"] = None
        root.destroy()

    buttons = ttk.Frame(root)
    buttons.pack(fill="x")
    ttk.Label(buttons, text="Ctrl+Enter to insert, Esc to discard", foreground="#666").pack(side="left")
    ttk.Button(buttons, text="Discard", command=discard).pack(side="right")
    ttk.Button(buttons, text="Insert", command=accept).pack(side="right", padx=(0, 6))

    # Enter has to stay a newline inside the box -- a dictated note has
    # paragraphs, and stealing Enter would make them unreachable.
    root.bind("<Control-Return>", accept)
    root.bind("<Escape>", discard)
    root.protocol("WM_DELETE_WINDOW", discard)

    root.update_idletasks()
    x = (root.winfo_screenwidth() - root.winfo_width()) // 2
    y = (root.winfo_screenheight() - root.winfo_height()) // 3
    root.geometry(f"+{x}+{y}")

    # The tool has no other window, so nothing else will bring this forward.
    root.lift()
    root.focus_force()
    root.mainloop()

    log.info("review %s", "accepted" if result["text"] is not None else "discarded")
    return result["text"]
