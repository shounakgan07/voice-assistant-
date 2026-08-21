"""The reporting dashboard: pick a patient, dictate, check, insert.

`report_review.py` is a modal that appears once a draft exists and disappears
when it is dealt with. This is the window a radiologist leaves open: the
worklist on the left, the patient and the format they are reporting in across
the top, the microphone in the middle, and the draft underneath.

It does not replace the hotkey. `Ctrl+Win` still starts and stops a dictation
from anywhere, including with this window in the background, and the button
here calls exactly the same `toggle` -- there is one recording path and one
state machine, and a second one would eventually disagree with the first.

**Threading.** Tk insists every call happens on the thread that made the root,
so this owns a thread and a root of its own. The dictation worker never touches
a widget: it puts a message on `inbox`, and `_pump` -- an `after` loop on the
Tk thread -- drains it. The only things read across the boundary are two
scalars, `app.state` and `recorder.level`, both single assignments the reader
cannot tear.

**Undo.** Each section is a `tk.Text` with `undo=True`, so Ctrl+Z and Ctrl+Y
are the toolkit's own implementation rather than a reimplementation of one, and
the separators are placed per edit so an undo steps by change rather than by
keystroke.
"""

from __future__ import annotations

import logging
import os
import queue
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

log = logging.getLogger("desktop.dashboard")

INK = "#101519"
MUTED = "#5A6672"
FAINT = "#8B96A2"
RULE = "#DDE3E8"
PANEL = "#FFFFFF"
GROUND = "#F4F6F7"
ACCENT = "#1B5B7E"
FLAG = "#A4560A"
ERROR = "#A32424"
OK = "#16704A"
TEMPLATED = "#8A6D1F"
REC = "#C62828"

BARS = 48
FRAME_MS = 50          # 20 fps, the rate overlay.py settled on


class Dashboard:
    """One window, one Tk thread. `open()` returns as soon as it is up."""

    def __init__(self, app):
        self.app = app
        self.inbox: queue.Queue = queue.Queue()
        self.root: tk.Tk | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()

        self._draft = None
        self._boxes: dict[str, tk.Text] = {}
        self._patients: list[dict] = []
        # Row number in the listbox -> index in `_patients`. Explicit, because
        # the rows-per-patient arithmetic it replaces breaks the moment a row
        # is added -- and breaks by selecting the wrong patient rather than by
        # raising.
        self._rows: dict[int, int] = {}
        self._selected: str | None = None
        self._record_started: float | None = None
        self._levels = [0.0] * BARS

    # -- lifecycle ---------------------------------------------------------

    def open(self) -> None:
        if self._thread and self._thread.is_alive():
            self.inbox.put(("raise", None))
            return
        self._thread = threading.Thread(target=self._run, name="dashboard", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=5)

    def is_open(self) -> bool:
        return bool(self.root) and bool(self._thread) and self._thread.is_alive()

    def post(self, kind: str, payload=None) -> None:
        """Called from any thread. The Tk thread acts on it."""
        self.inbox.put((kind, payload))

    def _run(self) -> None:
        try:
            self._build()
            self._ready.set()
            self.root.mainloop()
        except Exception:
            log.exception("dashboard failed")
        finally:
            self.root = None
            self._ready.set()

    # -- layout ------------------------------------------------------------

    def _build(self) -> None:
        self.root = tk.Tk()
        self.root.title("VG Vox - radiology reporting")
        self.root.geometry("1180x820")
        self.root.minsize(940, 680)
        self.root.configure(background=GROUND)

        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("TFrame", background=GROUND)
        style.configure("Panel.TFrame", background=PANEL)
        style.configure("TLabel", background=GROUND, foreground=INK)
        style.configure("Panel.TLabel", background=PANEL, foreground=INK)

        self._context_bar()
        body = ttk.Frame(self.root)
        body.pack(fill="both", expand=True, padx=12, pady=(0, 8))
        self._sidebar(body)

        right = ttk.Frame(body)
        right.pack(side="left", fill="both", expand=True, padx=(12, 0))
        self._mic_panel(right)
        self._error_banner(right)
        self._report_panel(right)
        self._footer()

        self.root.protocol("WM_DELETE_WINDOW", self._hide)
        self.root.bind("<Control-Return>", lambda _e: self._insert())
        self.root.bind("<Control-s>", lambda _e: self._save_draft())

        self._load_patients()
        self._refresh_context()
        self.root.after(FRAME_MS, self._pump)

    # --- top: who and what --------------------------------------------------

    def _context_bar(self) -> None:
        bar = tk.Frame(self.root, background=PANEL, highlightthickness=1,
                       highlightbackground=RULE)
        bar.pack(fill="x", padx=12, pady=12)

        left = tk.Frame(bar, background=PANEL)
        left.pack(side="left", padx=14, pady=11, fill="x", expand=True)

        self.patient_label = tk.Label(left, text="No patient selected", background=PANEL,
                                      foreground=INK, font=("Segoe UI", 14, "bold"),
                                      anchor="w")
        self.patient_label.pack(anchor="w")
        self.study_label = tk.Label(left, text="", background=PANEL, foreground=MUTED,
                                    font=("Segoe UI", 9), anchor="w")
        self.study_label.pack(anchor="w")

        right = tk.Frame(bar, background=PANEL)
        right.pack(side="right", padx=14, pady=9)

        tk.Label(right, text="DETECTED FORMAT", background=PANEL, foreground=FAINT,
                 font=("Segoe UI", 8, "bold")).grid(row=0, column=0, columnspan=3, sticky="e")

        self.format_var = tk.StringVar(value="-")
        self.format_box = ttk.Combobox(right, textvariable=self.format_var, width=26,
                                       state="readonly")
        self.format_box.grid(row=1, column=0, padx=(0, 6))
        self.format_box.bind("<<ComboboxSelected>>", self._on_format_change)

        self.confirm_button = tk.Button(right, text="Confirm", command=self._confirm_format,
                                        relief="flat", background=ACCENT, foreground="white",
                                        activebackground=ACCENT, font=("Segoe UI", 9, "bold"),
                                        padx=12, pady=3, cursor="hand2")
        self.confirm_button.grid(row=1, column=1)

        self.format_note = tk.Label(right, text="", background=PANEL, foreground=MUTED,
                                    font=("Segoe UI", 8))
        self.format_note.grid(row=2, column=0, columnspan=3, sticky="e", pady=(3, 0))

    # --- left: the worklist -------------------------------------------------

    def _sidebar(self, parent) -> None:
        side = tk.Frame(parent, background=PANEL, highlightthickness=1,
                        highlightbackground=RULE, width=252)
        side.pack(side="left", fill="y")
        side.pack_propagate(False)

        head = tk.Frame(side, background=PANEL)
        head.pack(fill="x", padx=12, pady=(11, 6))
        tk.Label(head, text="CASES", background=PANEL, foreground=FAINT,
                 font=("Segoe UI", 8, "bold")).pack(side="left")
        self.case_count = tk.Label(head, text="", background=PANEL, foreground=FAINT,
                                   font=("Segoe UI", 8))
        self.case_count.pack(side="right")
        tk.Button(head, text="↻", command=self._reload_cases, relief="flat",
                  background=PANEL, activebackground=PANEL, foreground=ACCENT,
                  font=("Segoe UI", 10), cursor="hand2",
                  borderwidth=0).pack(side="right", padx=(0, 6))

        wrap = tk.Frame(side, background=PANEL)
        wrap.pack(fill="both", expand=True, padx=8, pady=(0, 10))
        self.case_list = tk.Listbox(wrap, activestyle="none", borderwidth=0,
                                    highlightthickness=0, background=PANEL,
                                    foreground=INK, selectbackground="#E4EFF5",
                                    selectforeground=INK, font=("Segoe UI", 9))
        scroll = ttk.Scrollbar(wrap, orient="vertical", command=self.case_list.yview)
        self.case_list.configure(yscrollcommand=scroll.set)
        self.case_list.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.case_list.bind("<<ListboxSelect>>", self._on_patient_select)

    # --- middle: the microphone ---------------------------------------------

    def _mic_panel(self, parent) -> None:
        panel = tk.Frame(parent, background=PANEL, highlightthickness=1,
                         highlightbackground=RULE)
        panel.pack(fill="x")

        row = tk.Frame(panel, background=PANEL)
        row.pack(fill="x", padx=14, pady=12)

        self.record_button = tk.Button(row, text="  Start dictation  ", command=self._toggle,
                                       relief="flat", background=ACCENT, foreground="white",
                                       activebackground=ACCENT, font=("Segoe UI", 10, "bold"),
                                       padx=10, pady=7, cursor="hand2")
        self.record_button.pack(side="left")

        meta = tk.Frame(row, background=PANEL)
        meta.pack(side="left", padx=14)
        self.state_label = tk.Label(meta, text="Idle", background=PANEL, foreground=MUTED,
                                    font=("Segoe UI", 10, "bold"), anchor="w")
        self.state_label.pack(anchor="w")
        tk.Label(meta, text=f"Ctrl+Win works anywhere, even with this window behind",
                 background=PANEL, foreground=FAINT, font=("Segoe UI", 8)).pack(anchor="w")

        self.elapsed_label = tk.Label(row, text="00:00", background=PANEL, foreground=MUTED,
                                      font=("Consolas", 15))
        self.elapsed_label.pack(side="right")

        self.wave = tk.Canvas(panel, height=54, background=PANEL, highlightthickness=0)
        self.wave.pack(fill="x", padx=14, pady=(0, 12))

    def _error_banner(self, parent) -> None:
        self.banner = tk.Frame(parent, background="#FAEAEA", highlightthickness=1,
                               highlightbackground=ERROR)
        self.banner_label = tk.Label(self.banner, text="", background="#FAEAEA",
                                     foreground=ERROR, font=("Segoe UI", 9),
                                     wraplength=700, justify="left", anchor="w")
        self.banner_label.pack(side="left", padx=12, pady=9, fill="x", expand=True)
        self.retry_button = tk.Button(self.banner, text="Retry", command=self._retry,
                                      relief="flat", background=ERROR, foreground="white",
                                      activebackground=ERROR, font=("Segoe UI", 9, "bold"),
                                      padx=12, pady=3, cursor="hand2")
        self.retry_button.pack(side="right", padx=10)
        # Packed only when there is something wrong to say.

    # --- middle: the draft ---------------------------------------------------

    def _report_panel(self, parent) -> None:
        panel = tk.Frame(parent, background=PANEL, highlightthickness=1,
                         highlightbackground=RULE)
        panel.pack(fill="both", expand=True, pady=(10, 0))

        head = tk.Frame(panel, background=PANEL)
        head.pack(fill="x", padx=14, pady=(11, 4))
        tk.Label(head, text="DRAFT REPORT", background=PANEL, foreground=FAINT,
                 font=("Segoe UI", 8, "bold")).pack(side="left")
        self.draft_note = tk.Label(head, text="Nothing dictated yet", background=PANEL,
                                   foreground=MUTED, font=("Segoe UI", 8))
        self.draft_note.pack(side="left", padx=10)

        for text, command in (("Redo", self._redo), ("Undo", self._undo)):
            tk.Button(head, text=text, command=command, relief="flat", background=PANEL,
                      foreground=ACCENT, font=("Segoe UI", 9), cursor="hand2",
                      activebackground=PANEL).pack(side="right", padx=3)

        body = tk.Frame(panel, background=PANEL)
        body.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        self.canvas = tk.Canvas(body, background=PANEL, highlightthickness=0)
        scroll = ttk.Scrollbar(body, orient="vertical", command=self.canvas.yview)
        self.sections = tk.Frame(self.canvas, background=PANEL)
        self.sections.bind("<Configure>",
                           lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self._window = self.canvas.create_window((0, 0), window=self.sections, anchor="nw")
        self.canvas.bind("<Configure>",
                         lambda e: self.canvas.itemconfigure(self._window, width=e.width))
        self.canvas.configure(yscrollcommand=scroll.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.canvas.bind_all("<MouseWheel>",
                             lambda e: self.canvas.yview_scroll(-1 * (e.delta // 120), "units"))

    def _footer(self) -> None:
        foot = tk.Frame(self.root, background=GROUND)
        foot.pack(fill="x", padx=12, pady=(0, 12))

        self.status = tk.Label(foot, text="", background=GROUND, foreground=MUTED,
                               font=("Segoe UI", 9), anchor="w")
        self.status.pack(side="left")

        self.insert_button = tk.Button(foot, text="  Insert report  ", command=self._insert,
                                       relief="flat", background=OK, foreground="white",
                                       activebackground=OK, font=("Segoe UI", 10, "bold"),
                                       padx=12, pady=6, cursor="hand2", state="disabled")
        self.insert_button.pack(side="right")
        self.save_button = tk.Button(foot, text="Save draft", command=self._save_draft,
                                     relief="flat", background="#E6EBEF", foreground=INK,
                                     activebackground="#E6EBEF", font=("Segoe UI", 10),
                                     padx=12, pady=6, cursor="hand2", state="disabled")
        self.save_button.pack(side="right", padx=8)

    # -- the worklist ------------------------------------------------------

    def _load_patients(self) -> None:
        try:
            from radiology import dicom_context, worklist

            setting = (os.getenv("RADIOLOGY_CONTEXT") or "").strip()
            if setting.startswith("worklist:"):
                self._patients = worklist.load(setting[9:].strip())
            elif setting.startswith("dicom:"):
                from radiology import dicom_reader

                self._patients = [s.as_dict() for s in dicom_reader.scan(setting[6:].strip())]
            else:
                current = dicom_context.get_provider().current()
                self._patients = [] if current.is_empty() else [current.as_dict()]
        except Exception:
            log.exception("could not load the worklist")
            self._patients = []

        self.case_list.delete(0, "end")
        self._rows.clear()
        first_row: dict[int, int] = {}
        for index, patient in enumerate(self._patients):
            name = patient.get("patient_name") or patient.get("patient_id") or "unknown"
            study = patient.get("study_description") or " ".join(
                b for b in (patient.get("modality"), patient.get("body_part")) if b)
            first_row[index] = self.case_list.size()
            for row_text in (f" {name}", f"    {study}"):
                self._rows[self.case_list.size()] = index
                self.case_list.insert("end", row_text)
        self.case_count.configure(text=f"{len(self._patients)}")

        wanted = (os.getenv("RADIOLOGY_PATIENT") or "").strip()
        for index, patient in enumerate(self._patients):
            if wanted and (patient.get("patient_id") or "").lower() == wanted.lower():
                self.case_list.selection_set(first_row[index])
                self.case_list.see(first_row[index])
                self._selected = patient.get("patient_id")
                break

    def _reload_cases(self) -> None:
        """Re-read the worklist. A patient added since startup appears here."""
        self._load_patients()
        self._refresh_context()
        self.status.configure(text=f"{len(self._patients)} case(s) loaded")

    def _on_patient_select(self, _event=None) -> None:
        selection = self.case_list.curselection()
        if not selection:
            return
        index = self._rows.get(selection[0])
        if index is None or index >= len(self._patients):
            return
        patient = self._patients[index]
        self._selected = patient.get("patient_id")
        # The pipeline reads this on the next dictation, so selecting a patient
        # here is the same act as editing the setting -- there is one place the
        # answer lives.
        if self._selected:
            os.environ["RADIOLOGY_PATIENT"] = self._selected
        log.info("patient selected: %s", self._selected)
        self._refresh_context()

    # -- the context bar ---------------------------------------------------

    def _current_study(self) -> dict:
        try:
            from radiology import dicom_context

            return dicom_context.get_provider().current().as_dict()
        except Exception:
            log.exception("could not read the study context")
            return {}

    def _refresh_context(self) -> None:
        study = self._current_study()
        name = study.get("patient_name") or "No patient selected"
        bracket = " / ".join(b for b in (study.get("age"),
                                         {"M": "Male", "F": "Female"}.get(
                                             (study.get("sex") or "").upper(),
                                             study.get("sex") or "")) if b)
        self.patient_label.configure(text=f"{name}  ({bracket})" if bracket else name)

        bits = [b for b in (study.get("patient_id"), study.get("modality"),
                            study.get("body_part"), study.get("study_description")) if b]
        self.study_label.configure(text="   ·   ".join(bits) or "no study context")

        self._fill_formats(study)

    def _fill_formats(self, study: dict) -> None:
        try:
            from radiology import context as context_module
            from radiology import registry

            options = [f"{t['name']}  [{t['template_id']}]"
                       for t in registry.formats().values()]
            options += [f"{name}  [{tid}]" for tid, name in registry.choices()]
            self.format_box.configure(values=options)

            modality = (study.get("modality") or "").upper()
            authored = registry.authored_for(modality) if modality else None
            if authored:
                self.format_var.set(f"{authored['name']}  [{authored['template_id']}]")
                self.format_note.configure(
                    text=f"from the scan: {modality}", foreground=MUTED)
                return

            if study:
                detection = context_module.detect("", study)
                if detection.template_id:
                    template = registry.get(detection.template_id) or {}
                    self.format_var.set(
                        f"{template.get('name', detection.template_id)}  [{detection.template_id}]")
                    self.format_note.configure(
                        text=("confirm this is right" if detection.needs_confirmation
                              else f"from the scan: {detection.source}"),
                        foreground=FLAG if detection.needs_confirmation else MUTED)
                    return

            self.format_var.set("-")
            self.format_note.configure(text="no format detected", foreground=FLAG)
        except Exception:
            log.exception("could not work out the format")
            self.format_note.configure(text="could not detect a format", foreground=ERROR)

    def _chosen_template_id(self) -> str | None:
        label = self.format_var.get()
        return label.rsplit("[", 1)[1].rstrip("]") if "[" in label else None

    def _confirm_format(self) -> None:
        self.format_note.configure(text="confirmed", foreground=OK)

    def _on_format_change(self, _event=None) -> None:
        self.format_note.configure(text="chosen by you", foreground=MUTED)
        if self._draft is not None:
            self._regenerate()

    # -- recording ---------------------------------------------------------

    def _toggle(self) -> None:
        # The same entry point the hotkey uses. One state machine.
        self.app.toggle()

    def _pump(self) -> None:
        """Drain the inbox and repaint. Runs on the Tk thread, 20 times a second."""
        try:
            while True:
                kind, payload = self.inbox.get_nowait()
                if kind == "draft":
                    self._show_draft(payload)
                elif kind == "error":
                    self._show_error(payload)
                elif kind == "status":
                    self.status.configure(text=payload or "")
                elif kind == "raise":
                    self.root.deiconify()
                    self.root.lift()
                elif kind == "patients":
                    self._load_patients()
        except queue.Empty:
            pass

        self._paint_state()
        if self.root:
            self.root.after(FRAME_MS, self._pump)

    def _paint_state(self) -> None:
        state = getattr(self.app, "state", "idle")
        recording = state == "recording"

        if recording:
            if self._record_started is None:
                self._record_started = time.time()
            self.state_label.configure(text="Recording", foreground=REC)
            self.record_button.configure(text="  Stop and report  ", background=REC,
                                         activebackground=REC)
        else:
            self.state_label.configure(
                text={"busy": "Building the report..."}.get(state, "Idle"),
                foreground=FLAG if state == "busy" else MUTED)
            self.record_button.configure(text="  Start dictation  ", background=ACCENT,
                                         activebackground=ACCENT)
            if state != "busy":
                self._record_started = None

        if self._record_started:
            seconds = int(time.time() - self._record_started)
            self.elapsed_label.configure(text=f"{seconds // 60:02d}:{seconds % 60:02d}",
                                         foreground=REC)
        else:
            self.elapsed_label.configure(text="00:00", foreground=MUTED)

        level = 0.0
        if recording:
            try:
                level = float(getattr(self.app, "_recorder").level)
            except Exception:
                level = 0.0
        self._levels = self._levels[1:] + [level]
        self._draw_wave(recording)

    def _draw_wave(self, live: bool) -> None:
        canvas = self.wave
        canvas.delete("all")
        width = canvas.winfo_width() or 700
        height = canvas.winfo_height() or 54
        mid = height / 2
        step = max(2.0, width / BARS)
        for index, level in enumerate(self._levels):
            # Square-rooted so quiet speech is visible: raw RMS spends most of
            # its range near zero and the meter would look dead while working.
            amplitude = min(1.0, (level ** 0.5) * 1.6) * (mid - 3)
            amplitude = max(amplitude, 1.0)
            x = index * step + step / 2
            canvas.create_line(x, mid - amplitude, x, mid + amplitude,
                               fill=REC if live else "#D3DAE0",
                               width=max(1, int(step * 0.55)), capstyle="round")

    # -- the draft ---------------------------------------------------------

    def _show_draft(self, draft) -> None:
        self._draft = draft
        self.banner.pack_forget()
        for child in self.sections.winfo_children():
            child.destroy()
        self._boxes.clear()

        if draft is None:
            self.draft_note.configure(text="Nothing dictated yet")
            self.insert_button.configure(state="disabled")
            self.save_button.configure(state="disabled")
            return

        study = getattr(draft, "study", {}) or {}
        if study:
            self._refresh_context()
        if draft.template_id:
            template_name = draft.template_name or draft.template_id
            self.format_var.set(f"{template_name}  [{draft.template_id}]")

        flagged = set(draft.flagged_sections or [])
        templated = draft.templated_lines or {}

        for section_id in draft.section_order:
            title = draft.section_titles.get(section_id, section_id).upper()
            is_flagged = section_id in flagged

            header = tk.Frame(self.sections, background=PANEL)
            header.pack(fill="x", pady=(9, 0), padx=4)
            tk.Label(header, text=title, background=PANEL,
                     foreground=FLAG if is_flagged else INK,
                     font=("Segoe UI", 9, "bold")).pack(side="left")
            if is_flagged:
                tk.Label(header, text="  ⚠ check this", background=PANEL, foreground=FLAG,
                         font=("Segoe UI", 8)).pack(side="left")

            text = draft.sections.get(section_id, "") or ""
            box = tk.Text(self.sections, height=max(2, min(10, text.count("\n") + len(text) // 95 + 2)),
                          wrap="word", font=("Segoe UI", 10), undo=True, autoseparators=True,
                          maxundo=-1, relief="solid", borderwidth=1, highlightthickness=1,
                          highlightbackground=FLAG if is_flagged else "#CFD6DC",
                          highlightcolor=ACCENT)
            box.insert("1.0", text)
            marks = {t.strip() for t in templated.get(section_id, [])}
            if marks:
                box.tag_configure("templated", foreground=TEMPLATED)
                for line_no, line in enumerate(text.split("\n"), start=1):
                    if line.strip() in marks:
                        box.tag_add("templated", f"{line_no}.0", f"{line_no}.end")
            box.pack(fill="x", padx=4, pady=(2, 0))
            self._boxes[section_id] = box

        reasons = draft.review_reasons or []
        if reasons:
            frame = tk.Frame(self.sections, background=PANEL)
            frame.pack(fill="x", pady=(12, 4), padx=4)
            tk.Label(frame, text="CHECKS THAT NEED YOUR EYE", background=PANEL,
                     foreground=ERROR, font=("Segoe UI", 8, "bold")).pack(anchor="w")
            for reason in reasons[:10]:
                tk.Label(frame, text=f"• {reason}", background=PANEL, foreground=FLAG,
                         font=("Segoe UI", 8), wraplength=760, justify="left").pack(anchor="w")

        elapsed = getattr(draft, "elapsed_s", 0)
        self.draft_note.configure(
            text=f"{draft.template_name or ''} · {elapsed}s"
                 + (f" · {len(flagged)} section(s) flagged" if flagged else " · all checks passed"))
        self.insert_button.configure(state="normal")
        self.save_button.configure(state="normal")

    def _show_error(self, message: str) -> None:
        self.banner_label.configure(text=message or "The report could not be generated.")
        self.banner.pack(fill="x", pady=(10, 0), before=self.sections.master.master)
        self.insert_button.configure(state="disabled")

    def _retry(self) -> None:
        self.banner.pack_forget()
        self._regenerate()

    def _regenerate(self) -> None:
        if self._draft is None:
            return
        self.status.configure(text="Regenerating...")
        template_id = self._chosen_template_id()

        def work():
            try:
                from radiology import engine

                draft = engine.generate(self._draft.transcript,
                                        study=self._draft.study,
                                        template_id=template_id)
                self.post("draft", draft)
                self.post("status", "")
            except Exception as exc:
                log.exception("regeneration failed")
                self.post("error", f"Could not regenerate: {exc}")

        threading.Thread(target=work, name="regenerate", daemon=True).start()

    # -- edits -------------------------------------------------------------

    def _focused_box(self) -> tk.Text | None:
        widget = self.root.focus_get()
        return widget if isinstance(widget, tk.Text) and widget in self._boxes.values() else None

    def _undo(self) -> None:
        box = self._focused_box() or next(iter(self._boxes.values()), None)
        if box:
            try:
                box.edit_undo()
            except tk.TclError:
                pass          # nothing left to undo is not an error

    def _redo(self) -> None:
        box = self._focused_box() or next(iter(self._boxes.values()), None)
        if box:
            try:
                box.edit_redo()
            except tk.TclError:
                pass

    def _edited(self) -> dict[str, str]:
        return {sid: box.get("1.0", "end-1c") for sid, box in self._boxes.items()}

    # -- actions -----------------------------------------------------------

    def _insert(self) -> None:
        if self._draft is None:
            return
        from .report_review import assemble

        text = assemble(self._draft.section_order, self._draft.section_titles, self._edited(),
                        self._draft.header)
        if not text.strip():
            messagebox.showinfo("Nothing to insert", "Every section is empty.")
            return
        self.app.post_dashboard_insert(text)
        self.status.configure(text="Inserted.")

    def _save_draft(self) -> None:
        if self._draft is None:
            return
        import json
        from datetime import datetime

        study = self._draft.study or {}
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        suggested = f"{study.get('patient_id') or 'report'}-{stamp}.json"
        path = filedialog.asksaveasfilename(
            parent=self.root, title="Save draft", defaultextension=".json",
            initialfile=suggested,
            filetypes=[("Report draft", "*.json"), ("Text", "*.txt")])
        if not path:
            return

        from .report_review import assemble

        text = assemble(self._draft.section_order, self._draft.section_titles, self._edited(),
                        self._draft.header)
        try:
            if path.lower().endswith(".txt"):
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(text)
            else:
                payload = self._draft.as_dict()
                payload["sections"] = self._edited()
                payload["report_text"] = text
                payload["saved_at"] = datetime.now().isoformat(timespec="seconds")
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump(payload, fh, indent=2, ensure_ascii=False)
        except OSError as exc:
            messagebox.showerror("Could not save", str(exc))
            return
        log.info("draft saved: %s", path)
        self.status.configure(text=f"Saved to {path}")

    def _hide(self) -> None:
        # Closed rather than destroyed: the tray reopens it, and rebuilding the
        # window would lose an unfinished draft.
        if self.root:
            self.root.withdraw()
