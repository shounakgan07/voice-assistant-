"""The draft report, section by section, for the doctor to approve.

`review.py` shows one box of text because a prescription is one box of text.
A radiology report is not: it has sections the doctor edits independently, some
of which the model was confident about and some of which it was not, and
approving the whole thing on the strength of a paragraph that happens to read
well is the failure this window exists to prevent.

So each section gets its own editable box, and the ones a guard flagged are
marked. The doctor edits what is wrong and inserts the rest, rather than
choosing between accepting everything and retyping everything.

Three things here are load-bearing rather than decorative:

  The detected format is shown and changeable *before* the sections are read.
  If the template is wrong, every section below it is filed under the wrong
  heading, and there is no point reading them. Changing it regenerates.

  Every flagged section says what was flagged, in the words `validate.py`
  produced. "Review required" without a reason trains the doctor to click past
  it, and a warning that is always ignored is worse than no warning.

  Selecting a section shows the dictation it came from. A generated clinical
  document that cannot be traced to its source is not auditable, and the
  question a doctor actually asks -- "did I say that?" -- is answered here
  rather than by replaying the recording.

tkinter, for the reason review.py gives: it is in the standard library, and a
report window that added a GUI toolkit to the install would not survive contact
with "lightweight".
"""

from __future__ import annotations

import logging
import tkinter as tk
from tkinter import ttk

log = logging.getLogger("desktop.report_review")

FLAG = "#a4560a"
ERROR = "#b00020"
MUTED = "#666666"
OK = "#1a7f37"
TEMPLATED = "#8a6d1f"

# Newline, spelled out: this module builds a few strings by concatenation.
NL = "\n"


def assemble(section_order, section_titles, sections, header: str = "") -> str:
    """Render edited sections into the department's layout.

    Module level rather than a closure so it can be tested without opening a
    window: this is the exact string that lands in the report field, and it is
    the last thing to touch a clinical document before it leaves the tool.

    An empty section is dropped rather than written as a bare heading. The
    doctor deleting the contents of a section is them saying it does not apply,
    and a report that reads "IMPRESSION:" with nothing under it says something
    different and worse.

    `header` is the patient block, and goes above everything. It is passed in
    rather than read off the draft so this stays a pure function of its
    arguments -- the one string that leaves the tool as a clinical document is
    worth being able to test without building an app around it.

    A header with no sections under it returns nothing. A page carrying only a
    patient's name reads as an empty report rather than as no report, and the
    difference matters when it is sitting in a folder of real ones.
    """
    lines: list[str] = []
    for section_id in section_order:
        text = (sections.get(section_id) or "").strip()
        if not text:
            continue
        lines.append(f"{section_titles.get(section_id, section_id).upper()}:")
        lines.append(text)
        lines.append("")
    body = NL.join(lines).strip()
    if not body:
        return ""
    head = (header or "").strip()
    return f"{head}{NL}{NL}{body}" if head else body


def confirm(draft, regenerate=None, target_title: str = ""):
    """Show a draft report for approval.

    Returns the approved report text, or None if the doctor discarded it.
    `regenerate(template_id)` is called when the format is changed, and must
    return a new draft; without it the format selector is read-only.

    Runs on the worker thread and owns its Tk root for the life of the call,
    so every tkinter call happens on one thread -- the only condition tkinter
    actually imposes.
    """
    state = {"draft": draft, "text": None}

    root = tk.Tk()
    root.title("VG Vox - radiology report")
    root.attributes("-topmost", True)
    root.configure(padx=0, pady=0)
    root.geometry("860x720")

    outer = ttk.Frame(root, padding=(14, 12))
    outer.pack(fill="both", expand=True)

    # --- header: patient, study, and the format that was chosen -------------
    header = ttk.Frame(outer)
    header.pack(fill="x")

    title = ttk.Label(header, text="Draft report", font=("Segoe UI", 13, "bold"))
    title.pack(anchor="w")

    study_line = ttk.Label(header, text="", foreground=MUTED, font=("Segoe UI", 9))
    study_line.pack(anchor="w")

    format_row = ttk.Frame(outer)
    format_row.pack(fill="x", pady=(10, 4))
    ttk.Label(format_row, text="Report format", font=("Segoe UI", 10, "bold")).pack(side="left")

    format_var = tk.StringVar()
    format_box = ttk.Combobox(format_row, textvariable=format_var, width=34, state="readonly")
    format_box.pack(side="left", padx=(8, 8))

    format_note = ttk.Label(format_row, text="", font=("Segoe UI", 9))
    format_note.pack(side="left")

    # Which filed report this one is modelled on. Named rather than silent,
    # because the archive holds three tuberculosis reports and they are not
    # interchangeable -- the doctor should know which one shaped the wording.
    based_row = ttk.Frame(outer)
    based_row.pack(fill="x", pady=(2, 4))
    ttk.Label(based_row, text="Based on", font=("Segoe UI", 10, "bold")).pack(side="left")
    based_var = tk.StringVar()
    based_box = ttk.Combobox(based_row, textvariable=based_var, width=34, state="readonly")
    based_box.pack(side="left", padx=(28, 8))
    ttk.Label(based_row, text="a report from the library, for wording and standard lines",
              foreground=MUTED, font=("Segoe UI", 9)).pack(side="left")

    # --- why review was asked for -------------------------------------------
    reasons_frame = ttk.Frame(outer)
    reasons_frame.pack(fill="x", pady=(4, 0))

    # --- the sections --------------------------------------------------------
    body = ttk.Frame(outer)
    body.pack(fill="both", expand=True, pady=(8, 6))

    canvas = tk.Canvas(body, highlightthickness=0, borderwidth=0)
    scroll = ttk.Scrollbar(body, orient="vertical", command=canvas.yview)
    sections_frame = ttk.Frame(canvas)
    sections_frame.bind("<Configure>",
                        lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
    window = canvas.create_window((0, 0), window=sections_frame, anchor="nw")
    canvas.bind("<Configure>", lambda e: canvas.itemconfigure(window, width=e.width))
    canvas.configure(yscrollcommand=scroll.set)
    canvas.pack(side="left", fill="both", expand=True)
    scroll.pack(side="right", fill="y")

    def _wheel(event):
        canvas.yview_scroll(-1 * (event.delta // 120), "units")

    canvas.bind_all("<MouseWheel>", _wheel)

    # --- traceability panel ---------------------------------------------------
    trace_label = ttk.Label(outer, text="Dictated source", font=("Segoe UI", 9, "bold"))
    trace_label.pack(anchor="w")
    trace_box = tk.Text(outer, height=6, wrap="word", font=("Segoe UI", 9),
                        background="#f4f4f4", relief="flat")
    trace_box.pack(fill="x", pady=(2, 8))
    trace_box.tag_configure("spoken_head", foreground=FLAG, font=("Segoe UI", 9, "bold"))
    trace_box.tag_configure("spoken", foreground=FLAG)
    trace_box.configure(state="disabled")

    boxes: dict[str, tk.Text] = {}

    def show_trace(section_id: str) -> None:
        current = state["draft"]
        entries = current.trace.get(section_id, [])
        trace_box.configure(state="normal")
        trace_box.delete("1.0", "end")
        if entries:
            for entry in entries:
                trace_box.insert("end", f"• {entry['source'].strip()}\n")
        else:
            trace_box.insert("end", "Nothing in this section traces back to the dictation.")

        # When the transcript is a translation, the doctor's own words go in
        # too. The report is then two model outputs deep -- transcribed, then
        # translated -- and this is the only place a mistranslation is visible
        # at all: no guard can catch one, because the English traces perfectly
        # back to an English transcript that is itself the thing in question.
        if current.spoken:
            language = (current.spoken_language or "original").upper()
            header = NL + NL + "As spoken (" + language + ") -- check the English "
            trace_box.insert("end", header + "against it:" + NL, "spoken_head")
            trace_box.insert("end", current.spoken.strip(), "spoken")
        trace_box.configure(state="disabled")

    def render() -> None:
        """Draw the header, reasons and sections for the current draft."""
        current = state["draft"]

        for child in sections_frame.winfo_children():
            child.destroy()
        for child in reasons_frame.winfo_children():
            child.destroy()
        boxes.clear()

        study = current.study or {}
        bits = [b for b in (study.get("patient_id"), study.get("accession_number"),
                            study.get("study_description")) if b]
        detected = current.detection.get("examination") or current.template_name or ""
        study_line.configure(
            text=(" / ".join(bits) + "   •   " if bits else "") +
                 f"detected: {detected}"
                 + (f"  (from {current.detection.get('source')})" if current.detection.get("source") else "")
        )

        options = current.detection.get("all_templates") or []
        if options:
            format_box.configure(values=[f"{name}  [{tid}]" for tid, name in options])
        label = f"{current.template_name}  [{current.template_id}]" if current.template_id else ""
        format_var.set(label)
        format_box.configure(state="readonly" if regenerate else "disabled")

        if current.detection.get("needs_confirmation"):
            format_note.configure(text="⚠ confirm this is right", foreground=FLAG)
        elif current.detection.get("overridden_to"):
            format_note.configure(text="chosen by you", foreground=MUTED)
        else:
            confidence = current.detection.get("confidence")
            format_note.configure(text=f"confidence {confidence}" if confidence else "",
                                  foreground=MUTED)

        based_box.configure(values=list(current.exemplar_choices or []),
                            state="readonly" if regenerate else "disabled")
        based_var.set(current.exemplar_source or "(none)")

        templated_total = sum(len(v) for v in (current.templated_lines or {}).values())
        if templated_total:
            ttk.Label(reasons_frame,
                      text=(f"{templated_total} line(s) shown in amber are the department's "
                            f"standard wording, not your dictation — delete any that do not apply."),
                      foreground=TEMPLATED, wraplength=800, justify="left",
                      font=("Segoe UI", 9, "bold")).pack(anchor="w", pady=(0, 2))

        reasons = current.review_reasons
        if reasons:
            ttk.Label(reasons_frame, text="Checks that need your eye",
                      font=("Segoe UI", 9, "bold"), foreground=ERROR).pack(anchor="w")
            for reason in reasons[:8]:
                ttk.Label(reasons_frame, text=f"  • {reason}", foreground=FLAG,
                          wraplength=800, justify="left", font=("Segoe UI", 9)).pack(anchor="w")
        else:
            ttk.Label(reasons_frame, text="✓ Every check passed.", foreground=OK,
                      font=("Segoe UI", 9, "bold")).pack(anchor="w")

        for section_id in current.section_order:
            heading = current.section_titles.get(section_id, section_id).upper()
            flagged = section_id in (current.flagged_sections or [])

            row = ttk.Frame(sections_frame)
            row.pack(fill="x", pady=(8, 0))
            ttk.Label(row, text=heading, font=("Segoe UI", 10, "bold"),
                      foreground=FLAG if flagged else "#000000").pack(side="left")
            if flagged:
                ttk.Label(row, text="  ⚠ flagged", foreground=FLAG,
                          font=("Segoe UI", 9)).pack(side="left")

            text = current.sections.get(section_id, "") or ""
            box = tk.Text(sections_frame, height=max(2, min(11, text.count("\n") + len(text) // 90 + 2)),
                          wrap="word", font=("Segoe UI", 10), relief="solid", borderwidth=1,
                          highlightthickness=1,
                          highlightbackground=FLAG if flagged else "#cccccc",
                          highlightcolor="#4a90d9")
            box.insert("1.0", text)

            # Standard lines in amber, so the doctor can see at a glance which
            # statements they made and which the template supplied. They stay
            # editable: deleting one is how a doctor says it does not apply.
            templated = {t.strip() for t in (current.templated_lines or {}).get(section_id, [])}
            if templated:
                box.tag_configure("templated", foreground=TEMPLATED)
                for index, line in enumerate(text.split("\n"), start=1):
                    if line.strip() in templated:
                        box.tag_add("templated", f"{index}.0", f"{index}.end")

            box.pack(fill="x", pady=(2, 0))
            box.bind("<FocusIn>", lambda _e, s=section_id: show_trace(s))
            boxes[section_id] = box

        if current.section_order:
            show_trace(current.section_order[0])

    def _regenerate(template_id: str | None, exemplar_source: str | None) -> None:
        format_note.configure(text="regenerating...", foreground=MUTED)
        root.update_idletasks()
        try:
            state["draft"] = regenerate(template_id, exemplar_source)
        except Exception:
            log.exception("regeneration failed")
            format_note.configure(text="could not regenerate", foreground=ERROR)
            return
        render()

    def on_format_change(_event=None):
        if not regenerate:
            return
        label = format_var.get()
        if "[" not in label:
            return
        template_id = label.rsplit("[", 1)[1].rstrip("]")
        if template_id == state["draft"].template_id:
            return
        log.info("format changed to %s; regenerating", template_id)
        # The chosen example belongs to the old format, so it is dropped and
        # the best match for the new one is found instead.
        _regenerate(template_id, None)

    def on_based_change(_event=None):
        if not regenerate:
            return
        source = based_var.get()
        if not source or source == "(none)" or source == state["draft"].exemplar_source:
            return
        log.info("example report changed to %s; regenerating", source)
        _regenerate(state["draft"].template_id, source)

    format_box.bind("<<ComboboxSelected>>", on_format_change)
    based_box.bind("<<ComboboxSelected>>", on_based_change)

    # --- buttons --------------------------------------------------------------
    def collect() -> str:
        current = state["draft"]
        edited = {sid: box.get("1.0", "end-1c") for sid, box in boxes.items()}
        return assemble(current.section_order, current.section_titles, edited, current.header)

    def insert(_event=None):
        state["text"] = collect()
        root.destroy()

    def discard(_event=None):
        state["text"] = None
        root.destroy()

    buttons = ttk.Frame(outer)
    buttons.pack(fill="x")
    ttk.Label(buttons, text=f"Ctrl+Enter to insert into {target_title or 'the field'}, Esc to discard",
              foreground=MUTED, font=("Segoe UI", 9)).pack(side="left")
    ttk.Button(buttons, text="Discard", command=discard).pack(side="right")
    ttk.Button(buttons, text="Insert report", command=insert).pack(side="right", padx=(0, 6))

    # Enter stays a newline inside a section -- a findings paragraph has lines,
    # and stealing Enter would make them unreachable.
    root.bind("<Control-Return>", insert)
    root.bind("<Escape>", discard)
    root.protocol("WM_DELETE_WINDOW", discard)

    render()

    root.update_idletasks()
    x = (root.winfo_screenwidth() - root.winfo_width()) // 2
    y = max(0, (root.winfo_screenheight() - root.winfo_height()) // 3)
    root.geometry(f"+{x}+{y}")

    root.lift()
    root.focus_force()
    root.mainloop()

    log.info("report review %s", "accepted" if state["text"] is not None else "discarded")
    return state["text"]
