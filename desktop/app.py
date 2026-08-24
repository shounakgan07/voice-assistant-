"""The state machine that ties the hotkey to the typed transcript.

Three states -- idle, recording, working -- and one rule about threads: the
hotkey arrives on the message-loop thread, and Windows unhooks a low-level
keyboard hook whose callback takes longer than LowLevelHooksTimeout (300 ms by
default). Transcription takes seconds. So the hook does nothing but drop a
token on a queue, and a single worker thread does all the slow work. A hook
that unhooks itself under load would leave the doctor pressing a dead key.
"""

from __future__ import annotations

import logging
import os
import queue
import threading

from . import (appwindow, audio, dashboard as dashboard_module, inject, layout,
               pipeline, refine, report_review, review)
from .keys import ChordListener, ChordSpec
from .overlay import Overlay
from .tray import Tray
from .win32 import foreground_title

log = logging.getLogger("desktop.app")

IDLE, RECORDING, WORKING = "idle", "recording", "busy"

# DESKTOP_MODE
#
#   dictation   what this tool has always done: correct the transcript and put
#               it in the field. Unchanged, and the default.
#   radiology   sort the dictation into the department's report template and
#               show it for approval first.
#   auto        radiology when a DICOM viewer has told us which study is open,
#               dictation when it has not.
#   trigger     radiology only when the doctor asks for a format by name --
#               "refer the CT format" -- and plain dictation otherwise. The
#               instruction is cut out of the transcript before the report is
#               built, so it is never read back as a finding.
#
# `auto` is the setting that makes one hotkey serve both jobs. A radiologist
# reading a scan gets a structured report; the same person dictating a letter
# five minutes later gets their text, because no study is open. Nothing about
# the mode changes what the microphone, Whisper or the corrector do.
DICTATION, RADIOLOGY, AUTO, TRIGGER = "dictation", "radiology", "auto", "trigger"


def _env(key: str, default: str) -> str:
    # server/.env is already parsed into the environment by importing config,
    # so DESKTOP_* keys can live in the same file as the model settings.
    value = os.getenv(key)
    return value if value else default


class DictationApp:
    def __init__(self):
        self.hotkey = ChordSpec(_env("DESKTOP_HOTKEY", "ctrl+win"))
        self.review_mode = _env("DESKTOP_REVIEW", "flagged").lower()
        self.language = _env("DESKTOP_LANGUAGE", "") or None
        self.max_seconds = int(_env("DESKTOP_MAX_SECONDS", "600"))
        self.insert_method = _env("DESKTOP_INSERT", "paste").lower()
        # Measured on this pipeline: real dictation averages ~0.85 per-word
        # confidence, an empty room ~0.07. 0.45 sits in the gap with room on
        # both sides. See pipeline.mean_confidence.
        self.min_confidence = float(_env("DESKTOP_MIN_CONFIDENCE", "0.45"))
        # Whisper's own "this segment is not speech" estimate. Real dictation
        # measured 0.003 here, so 0.6 is nowhere near the speech distribution.
        self.max_no_speech = float(_env("DESKTOP_MAX_NO_SPEECH", "0.6"))
        self.mode = _env("DESKTOP_MODE", DICTATION).lower()
        # Dictate in any language Whisper decodes, report in English. Off by
        # default: it makes the transcript a model output rather than a record
        # of what was said, which weakens every guard that checks the report
        # against it. See pipeline.run.
        self.translate = _env("DESKTOP_TRANSLATE", "off").lower() in ("on", "1", "true", "yes")
        # Lay a plain dictation out as text a person would have typed: one line
        # per medicine, bullets where the doctor asked for them. Layout only
        # moves words; see desktop/layout.py.
        self.layout = _env("DESKTOP_LAYOUT", "on").lower() in ("on", "1", "true", "yes")

        self.state = IDLE
        # False until the models have finished loading. The hotkey is armed by
        # the message loop about twenty seconds before that happens, and every
        # press in the gap used to advance the state machine anyway: the
        # transition runs on the hook thread while the worker is still inside
        # warm(), so nothing was there to say no. Two presses queued a start and
        # a stop, which then replayed back to back the moment loading finished
        # -- a quarter-second recording, "no speech in 0.0s", and nothing to
        # show for a dictation the doctor had already spoken out loud.
        self.ready = False
        self._told_loading = 0.0        # so nine impatient presses are one balloon
        # Read by the dashboard, written here. Single assignments of immutable
        # values, so a reader on another thread sees one or the other and never
        # half of either.
        self.current_draft = None
        self.draft_version = 0          # bumped so the page knows to re-fetch
        self.recording_started = None
        self.last_error = None
        self.forced_template = None     # the format the doctor picked in the UI
        self.dictate_target = None      # a section to dictate into, or None
        self.web_url = None             # the dashboard's address once it is served
        self.finalized = None           # the last report signed off, for the page

        self._lock = threading.Lock()
        self._jobs: queue.Queue = queue.Queue()
        self._recorder = audio.Recorder(max_seconds=self.max_seconds)
        self._target = None

        self.overlay = Overlay()
        self.overlay.level_source = lambda: self._recorder.level

        self.tray = Tray(
            title=f"VG Vox - {self.hotkey.label()}",
            on_toggle=self.toggle,
            on_quit=self._shutdown,
            overlay=self.overlay,
            on_dashboard=self.open_dashboard,
        )
        # Built on demand: a radiologist who never opens it pays nothing, and
        # the tray still works on a machine where Tk cannot start at all.
        self.dashboard = None
        self.window_mode = False        # True once the app owns a window of its own

        self.listener = ChordListener(self.hotkey, self.toggle)
        self._worker = threading.Thread(target=self._run_worker, name="dictation", daemon=True)

    # -- lifecycle ---------------------------------------------------------

    def run(self) -> None:
        self._worker.start()
        self.listener.start()
        if self._kind() == "app" and appwindow.available():
            self._run_windowed()
            return
        if _env("DESKTOP_DASHBOARD", "off").lower() in ("on", "1", "true", "yes"):
            self.open_dashboard()
        try:
            self.tray.run()   # blocks, pumping the message loop
        finally:
            self.listener.stop()

    def _run_windowed(self) -> None:
        """The app as a window, with the tray behind it rather than instead of it.

        The two message loops swap places. WebView2 wants the thread it was
        started on, so it gets the main one; the tray moves to a thread of its
        own, which costs nothing because `Tray.run` creates its window and
        pumps it in the same call.

        `webview.start` returns only when the window is destroyed, and closing
        it does not destroy it -- so this blocks until Quit, exactly as
        `tray.run` used to.
        """
        from . import webui

        self.web_url = webui.serve(self)
        self.window_mode = True
        threading.Thread(target=self.tray.run, name="tray", daemon=True).start()
        try:
            appwindow.start(self.web_url, on_hidden=self._still_listening)
        finally:
            self.window_mode = False
            self.listener.stop()

    def _bring_forward(self) -> None:
        """Put the window in front, now that there is a report on it.

        Not when the hotkey is pressed. A radiologist dictates while reading
        the scan, and a window that jumped in front of the images the moment
        they started speaking would be taking the screen away at exactly the
        wrong time. Nothing moves while they talk -- the recording pill at the
        bottom of the screen is the whole of the feedback -- and the dashboard
        comes back on its own when there is something to read.

        Also on failure, deliberately. A draft that could not be built is the
        case where the doctor most needs to see the screen, and a tool that
        surfaces itself for good news and stays hidden for bad news is one
        nobody should trust with a report.
        """
        if self.window_mode:
            appwindow.show()

    # -- where finished work goes ------------------------------------------
    #
    # Both were spelled out twice, in `finalize_report` and in the page's save
    # handler, which is one copy too many for a path that decides where a
    # clinical document lands.

    @staticmethod
    def drafts_dir():
        from pathlib import Path

        return Path(_env("RADIOLOGY_DRAFTS", "")
                    or Path.home() / "Documents" / "VGVox drafts")

    @staticmethod
    def reports_dir():
        from pathlib import Path

        return Path(_env("RADIOLOGY_REPORTS", "")
                    or Path.home() / "Documents" / "VGVox reports")

    def history(self, limit: int = 60) -> list[dict]:
        """Everything already saved or signed, newest first.

        Read off the disk each time rather than kept in memory. The folders
        are the record -- a report the app has forgotten is still a report --
        and a doctor who copied one in from another machine should see it
        here too.

        The id is the file stem, never a path. The page sends it back to ask
        for the contents, and a path from the page is a path the page could
        have made up.
        """
        import json
        from datetime import datetime

        out = []
        for folder, kind in ((self.reports_dir(), "final"), (self.drafts_dir(), "draft")):
            if not folder.is_dir():
                continue
            for path in folder.glob("*.json"):
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    log.warning("unreadable history file: %s", path)
                    continue
                study = data.get("study") or {}
                when = data.get("finalised_at") or data.get("saved_at") or ""
                if not when:
                    when = datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds")
                out.append({
                    "id": f"{kind}:{path.stem}",
                    "kind": kind,
                    "patient": study.get("patient_name") or study.get("patient_id") or "Unknown",
                    "patient_id": study.get("patient_id") or "",
                    "examination": (data.get("detection") or {}).get("examination")
                                   or study.get("study_description") or "",
                    "format": data.get("template_name") or "",
                    "when": when,
                    "characters": len(data.get("report_text") or ""),
                })
        out.sort(key=lambda item: item["when"], reverse=True)
        return out[:limit]

    def _history_file(self, item_id: str):
        """Resolve an id back to a file, refusing anything that leaves the folder."""
        kind, _, stem = (item_id or "").partition(":")
        folder = {"final": self.reports_dir(), "draft": self.drafts_dir()}.get(kind)
        if folder is None or not stem:
            return None
        path = (folder / f"{stem}.json").resolve()
        # A stem containing .. or a separator would otherwise reach outside the
        # folder. The page never sends one; something else might.
        if folder.resolve() not in path.parents:
            log.warning("history id escapes its folder: %r", item_id)
            return None
        return path if path.is_file() else None

    def history_item(self, item_id: str) -> dict:
        """One saved report, as text and as sections."""
        import json

        from .report_review import assemble

        path = self._history_file(item_id)
        if path is None:
            return {"error": "that report is no longer there"}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return {"error": f"could not read it: {exc}"}

        text = data.get("report_text")
        if not text:
            text = assemble(data.get("section_order") or [],
                            data.get("section_titles") or {},
                            data.get("sections") or {},
                            data.get("header") or "")
        return {
            "id": item_id,
            "kind": item_id.split(":", 1)[0],
            "text": text,
            "header": data.get("header") or "",
            "study": data.get("study") or {},
            "template_name": data.get("template_name") or "",
            "when": data.get("finalised_at") or data.get("saved_at") or "",
            "reopenable": item_id.startswith("draft:"),
        }

    def reopen_history(self, item_id: str) -> dict:
        """Put a saved draft back on the dashboard to carry on editing.

        Drafts only. A finalised report has been signed, and re-opening one
        for editing without saying so would make the signature mean less than
        it should -- it can be read and copied from the history panel, and a
        correction to it is a new report.
        """
        import json

        from radiology.engine import Draft

        if not (item_id or "").startswith("draft:"):
            return {"error": "a finalised report cannot be reopened for editing"}
        path = self._history_file(item_id)
        if path is None:
            return {"error": "that draft is no longer there"}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return {"error": f"could not read it: {exc}"}

        known = {f for f in Draft.__dataclass_fields__}
        fields = {k: v for k, v in data.items() if k in known}
        # `ok` is required and says whether the draft was buildable. A file on
        # disk is one that was built, whatever it does or does not record --
        # and a draft saved before the field existed must still reopen.
        fields["ok"] = True
        fields.pop("reason", None)
        draft = Draft(**fields)
        self.current_draft = draft
        self.finalized = None
        self.last_error = None
        self.draft_version += 1
        log.info("reopened draft %s", item_id)
        return {"ok": True, "template_name": draft.template_name}

    def toggle_pause(self) -> dict:
        """Pause or resume the dictation in progress.

        The recording is not ended and nothing is transcribed. What is spoken
        while paused is discarded -- see `audio.Recorder.pause` -- so the
        transcript reads as though the interruption never happened.
        """
        if self.state != RECORDING:
            return {"error": "nothing is being recorded"}
        if self._recorder.paused:
            self._recorder.resume()
            self.tray.set_state(RECORDING, "Recording")
        else:
            self._recorder.pause()
            self.tray.set_state(RECORDING, "Paused")
        return {"ok": True, "paused": self._recorder.paused}

    def _still_listening(self) -> None:
        """Say, once, that closing the window did not close the app.

        Otherwise the hotkey keeps working and the microphone keeps being
        armed with nothing on screen to say so, which is the one behaviour a
        recording tool must never have.
        """
        self.tray.notify(
            "VG Vox is still listening",
            f"{self.hotkey.label()} still starts a dictation. Open the window "
            "again from the tray icon, or quit from there.")

    def _shutdown(self) -> None:
        # Destroying the window is what lets `webview.start` return; without
        # it, Quit would stop the tray and leave the process alive with a
        # window nobody can reach.
        appwindow.close()
        self._jobs.put(("quit", None))

    def show_web_dashboard(self) -> None:
        """Serve the dashboard and open it in the browser.

        Started once and left running; opening it again just points the browser
        at the same URL rather than binding a second port.
        """
        import webbrowser

        from . import webui

        try:
            if not self.web_url:
                self.web_url = webui.serve(self)
            webbrowser.open(self.web_url)
        except Exception:
            log.exception("could not start the web dashboard")
            self.tray.notify("Dashboard unavailable",
                             "The reporting page could not be served; the hotkey still works.")

    def show_dashboard(self) -> None:
        """Open the reporting window, or bring it forward if it is already up."""
        try:
            if self.dashboard is None:
                self.dashboard = dashboard_module.Dashboard(self)
            self.dashboard.open()
        except Exception:
            # A dashboard that will not start must not take the hotkey with it.
            log.exception("could not open the dashboard")
            self.tray.notify("Dashboard unavailable",
                             "The reporting window could not be opened; the hotkey still works.")

    @staticmethod
    def _kind() -> str:
        return _env("DESKTOP_DASHBOARD_KIND", "app").lower()

    def open_dashboard(self) -> None:
        """Whichever dashboard is configured.

        `app`    the dashboard in a window of the app's own -- the default
        `web`    the same page, in whatever browser is set as default
        `window` the tkinter one: no browser, no port, and nothing to install

        In `app` this is the tray's "Dashboard" item bringing the window back
        after it was closed, so it shows rather than creates: the window was
        made once, on the main thread, by `_run_windowed`.
        """
        if self.window_mode:
            appwindow.show()
        elif self._kind() == "window":
            self.show_dashboard()
        else:
            self.show_web_dashboard()

    def _dashboard_open(self) -> bool:
        """Whether a draft has somewhere to go other than a modal.

        Either kind counts. Checking only the tkinter one meant that with the
        page served -- the default -- a finished dictation opened the old modal
        window on top of the browser, which is the opposite of the point.
        """
        return bool(self.web_url) or bool(self.dashboard and self.dashboard.is_open())

    def _window_dashboard_open(self) -> bool:
        return bool(self.dashboard and self.dashboard.is_open())

    def dictate_into(self, section_id: str | None) -> None:
        """Send the next dictation into one section instead of building a report.

        The VG Vox button beside a section. What follows is transcribed and
        corrected exactly as always and then appended to that section -- no
        template detection, no re-sorting, and none of the other sections
        touched, because the doctor is fixing one paragraph rather than
        redoing the report.
        """
        self.dictate_target = section_id
        log.info("next dictation goes into %s", section_id or "the whole report")
        if self.state == IDLE:
            self.toggle()

    def regenerate_draft(self, template_id: str | None) -> None:
        """Rebuild the current draft, optionally in a different format."""
        if self.current_draft is None:
            return
        self._jobs.put(("regenerate", template_id))

    def finalize_report(self, sections: dict) -> dict:
        """Complete the report where it was written.

        The report does not leave the dashboard. It is written to the drafts
        folder, marked final, and stays on screen -- a radiologist finishing a
        report should not have to find another window to put it in, and pasting
        into whatever happened to be focused is how a report lands in the wrong
        application.

        Inserting into an external field is still available and still what the
        plain dictation path does; it is just no longer the only way to finish.
        """
        import json
        from datetime import datetime
        from pathlib import Path

        from .report_review import assemble

        draft = self.current_draft
        if draft is None:
            return {"error": "there is no draft to finalise"}

        merged = {sid: sections.get(sid, draft.sections.get(sid, "") or "")
                  for sid in draft.section_order}
        text = assemble(draft.section_order, draft.section_titles, merged, draft.header)
        if not text.strip():
            return {"error": "every section is empty"}

        folder = self.reports_dir()
        folder.mkdir(parents=True, exist_ok=True)
        study = draft.study or {}
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        stem = f"{study.get('patient_id') or 'report'}-{stamp}"

        (folder / f"{stem}.txt").write_text(text, encoding="utf-8")
        payload = draft.as_dict()
        payload["sections"] = merged
        payload["report_text"] = text
        payload["finalised_at"] = datetime.now().isoformat(timespec="seconds")
        (folder / f"{stem}.json").write_text(
            json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

        draft.sections.update(merged)
        self.finalized = {
            "text": text,
            "path": str(folder / f"{stem}.txt"),
            "patient": study.get("patient_name") or study.get("patient_id") or "",
            "at": payload["finalised_at"],
        }
        self.draft_version += 1
        log.info("report finalised: %s", folder / f"{stem}.txt")
        self.tray.set_state(IDLE, "Report finalised")
        return {"ok": True, "path": self.finalized["path"], "characters": len(text)}

    def post_dashboard_insert(self, text: str) -> None:
        """Insert what the doctor approved in the dashboard.

        Queued rather than done here: this is called on the dashboard's Tk
        thread, and restoring a window and driving the clipboard belong to the
        worker like every other slow, Win32-touching thing.
        """
        self._jobs.put(("insert", text))

    # -- the hotkey --------------------------------------------------------

    def toggle(self) -> None:
        """Called from the hook and from the tray.

        This runs *on the message-loop thread*, inside the hook callback, so it
        may do nothing that blocks. Windows drops a low-level keyboard hook
        whose callback overruns LowLevelHooksTimeout -- 300 ms by default -- and
        it does so silently: the hotkey simply stops working, with no error
        anywhere. Opening the microphone here cost exactly that, and the second
        press of a dictation went missing until the recording hit its cap.

        So: one fast API call to note the target window, a state transition, and
        a token on the queue. Everything else belongs to the worker.
        """
        if not self.ready:
            # Turned away, not remembered. A press that is queued and replayed
            # later is worse than one refused now: by the time it fires the
            # doctor has moved on, and the recording it starts captures the
            # wrong moment -- or, if they pressed twice, starts and stops
            # inside the same quarter second and captures nothing at all.
            log.info("still loading; hotkey ignored")
            self._loading_notice()
            return

        with self._lock:
            state = self.state
            if state == IDLE:
                self.state = RECORDING
            elif state == RECORDING:
                self.state = WORKING

        if state == IDLE:
            # GetForegroundWindow is a handle lookup and returns immediately.
            # Reading the window's *title* is not -- that is a SendMessage into
            # another process, which blocks for as long as that process feels
            # like -- so it is left to the worker.
            self._target = inject.capture_target()
            self._jobs.put(("start", None))
        elif state == RECORDING:
            self._jobs.put(("stop", None))
        else:
            # Pressing the hotkey again while a note is transcribing is almost
            # always impatience, not a request for a second dictation.
            log.info("busy; ignoring hotkey")

    def _loading_notice(self) -> None:
        """Tell them it is coming up, at most once every few seconds.

        Called from the hook callback, so it must not block: tray.notify only
        puts a tuple on a queue and posts a message, which is why it is safe
        here and opening the microphone was not.
        """
        import time

        now = time.time()
        if now - self._told_loading < 5.0:
            return
        self._told_loading = now
        self.tray.notify("VG Vox is still starting",
                         "The speech model is still loading. This takes about "
                         "twenty seconds after launch -- the hotkey will work "
                         "as soon as the tray icon stops spinning.")

    def _start_recording(self) -> None:
        if self._target:
            log.info("target window: %r", foreground_title(self._target))
        try:
            self._recorder.start()
        except Exception as exc:
            log.exception("could not open the microphone")
            with self._lock:
                self.state = IDLE
            self.tray.set_state(IDLE)
            self.tray.notify("Microphone unavailable", str(exc))
            return
        import time

        self.recording_started = time.time()
        self.tray.set_state(RECORDING, f"Recording - {self.hotkey.label()} to stop")
        self.overlay.show(RECORDING)

    # -- worker ------------------------------------------------------------

    def _run_worker(self) -> None:
        try:
            pipeline.warm()
            refine.warm()
            self.ready = True
            self.tray.set_state(IDLE, f"VG Vox - {pipeline.describe()}")
        except Exception as exc:
            log.exception("model failed to load")
            self.tray.set_state("error", "Model failed to load")
            self.tray.notify("VG Vox", f"Model failed to load: {exc}")

        while True:
            kind, _payload = self._jobs.get()
            if kind == "quit":
                return
            if kind == "start":
                self._start_recording()
            elif kind == "regenerate":
                try:
                    from radiology import engine as radiology_engine

                    draft = self.current_draft
                    self.tray.set_state(WORKING, "Rebuilding the report...")
                    self.current_draft = radiology_engine.generate(
                        draft.transcript, study=draft.study, template_id=_payload,
                        spoken=draft.spoken, spoken_language=draft.spoken_language)
                    self.draft_version += 1
                    self.last_error = None
                except Exception as exc:
                    log.exception("regeneration failed")
                    self.last_error = f"Could not rebuild the report: {exc}"
                finally:
                    self.tray.set_state(IDLE)
            elif kind == "insert":
                if not inject.restore_target(self._target):
                    self.tray.notify("Could not reach the field",
                                     "The window you dictated into is gone; nothing was inserted.")
                else:
                    inject.insert(_payload, self.insert_method)
            elif kind == "stop":
                try:
                    self._finish_recording()
                except Exception as exc:
                    log.exception("dictation failed")
                    self.tray.notify("Dictation failed", str(exc))
                finally:
                    self.recording_started = None
                    with self._lock:
                        self.state = IDLE
                    self.tray.set_state(IDLE)
                    # Belt and braces: every path out of _finish_recording
                    # should have hidden it already, including the failures.
                    self.overlay.hide()

    def _finish_recording(self) -> None:
        clip = self._recorder.stop()
        if self._recorder.overflowed:
            log.warning("recording hit the %ds cap", self.max_seconds)

        self.tray.set_state(WORKING, "Transcribing...")
        self.overlay.show(WORKING)

        if audio.is_silent(clip):
            log.info("no speech in %.1fs of audio; nothing to type", len(clip) / pipeline.SAMPLE_RATE)
            self.tray.notify("Nothing heard", "No speech was detected, so nothing was typed.")
            return

        result = pipeline.run(clip, self.language, translate=self.translate)
        text = result["transcript"].strip()
        if not text:
            self.tray.notify("Nothing heard", "The transcript came back empty.")
            return

        if pipeline.is_hallucination(result["raw_transcript"]):
            log.info("discarding known hallucination: %r", result["raw_transcript"])
            self.tray.notify("Nothing heard", "Only background noise was picked up, so nothing was inserted.")
            return

        if result["no_speech_prob"] > self.max_no_speech:
            log.info(
                "discarding: no_speech_prob %.2f over %.2f (%r)",
                result["no_speech_prob"], self.max_no_speech, result["raw_transcript"],
            )
            self.tray.notify("Nothing heard", "That did not sound like speech, so nothing was inserted.")
            return

        if result.get("original_transcript"):
            log.info("spoken (%s): %s", result.get("spoken_language"),
                     result["original_transcript"])
        log.info("raw: %s", result["raw_transcript"])
        log.info("corrected: %s (confidence %.2f)", text, result["confidence"])

        # After the guards, so nothing is spent refining a transcript that was
        # about to be discarded, and before the review window, so what the
        # doctor approves is what gets inserted.
        text = refine.apply(text, result["language"])

        # Down before the review window can appear. The pill is topmost and
        # click-through, so left up it would float over the dialog asking the
        # doctor to check a dose -- and be unclickable while doing it.
        self.overlay.hide()

        # A section was asked for by name, so this dictation is an edit to that
        # section rather than a new report. Everything before this point is
        # unchanged -- the same transcription, the same corrector, the same
        # refinement and its guards.
        if self.dictate_target:
            section = self.dictate_target
            self.dictate_target = None
            self._append_to_section(section, text)
            return None

        requested = None
        if self.mode == TRIGGER:
            from radiology import trigger as trigger_module

            requested = trigger_module.find(text)
            if requested:
                # The instruction is not a finding. Cutting it here means
                # nothing downstream -- corrector, model, guards, report --
                # ever sees "refer the CT format" as something said about the
                # patient.
                text = requested.transcript

        if requested or self._radiology_wanted():
            text = self._radiology_report(text, result, requested)
            if text is None:
                # None means the draft was handed to the dashboard and there is
                # nothing left to insert -- the ordinary, successful ending for
                # a report. It was logged as "discarded", which reads in a log
                # exactly like the dictation having been thrown away, and sent
                # an hour of debugging in the wrong direction.
                log.info("draft handed to the dashboard; nothing inserted")
                return
        else:
            if self.layout:
                # Before the review window, so what the doctor approves is what
                # gets inserted -- and so they see the layout rather than
                # discovering it after the fact.
                text = layout.format_dictation(text)
            text = self._maybe_review(text, result)
            if text is None:
                log.info("discarded")
                return

        if not inject.restore_target(self._target):
            # Pasting into whatever happens to be in front instead is how a
            # prescription ends up in a chat window. Refuse and say why.
            self.tray.notify("Could not reach the field", "The window you dictated into is gone; nothing was inserted.")
            return
        inject.insert(text, self.insert_method)

    def _append_to_section(self, section_id: str, text: str) -> None:
        """Add a dictated sentence to one section of the current draft.

        Appended rather than replaced: the doctor pressed the button beside a
        section that already says something, and the obvious reading is that
        they are adding to it. Deleting what is there would be a destructive
        answer to an ambiguous gesture.
        """
        draft = self.current_draft
        if draft is None or section_id not in draft.sections:
            log.info("no draft to dictate into; inserting the text instead")
            self.last_error = ("There is no draft open, so the dictation was inserted "
                               "as text instead.")
            if inject.restore_target(self._target):
                inject.insert(text, self.insert_method)
            return

        existing = (draft.sections.get(section_id) or "").rstrip()
        draft.sections[section_id] = f"{existing}\n{text}".strip() if existing else text
        self.draft_version += 1
        log.info("added %d characters to %s", len(text), section_id)
        self.tray.set_state(IDLE, f"Added to {draft.section_titles.get(section_id, section_id)}")

    # -- radiology ---------------------------------------------------------

    def _radiology_wanted(self) -> bool:
        """Whether this dictation should become a structured report.

        Under `auto` the question is whether a viewer has told us which study
        is open. That is the honest test: a report needs an examination to be a
        report of, and inferring one from the words alone would mean every
        dictation containing "chest" got filed as a chest report.
        """
        if self.mode == RADIOLOGY:
            return True
        # In trigger mode a report is produced only when one was asked for, and
        # that decision is made from the transcript rather than here.
        if self.mode != AUTO:
            return False
        try:
            from radiology import dicom_context

            return not dicom_context.get_provider().current().is_empty()
        except Exception:
            log.exception("could not read the study context; staying in dictation mode")
            return False

    def _radiology_report(self, text: str, result: dict | None = None,
                          requested=None) -> str | None:
        """Generate a draft report and show it for approval.

        Every failure here falls back to the corrected transcript rather than
        losing the dictation. The radiology path is an addition to a tool that
        already worked, and a doctor who has just spoken for ninety seconds is
        owed their words even when the report model is missing, slow to load or
        broken.
        """
        try:
            from radiology import engine as radiology_engine
        except Exception:
            log.exception("radiology engine unavailable; inserting the transcript")
            return text

        self.tray.set_state(WORKING, "Building the report...")
        try:
            draft = radiology_engine.generate(
                text,
                spoken=(result or {}).get("original_transcript"),
                spoken_language=(result or {}).get("spoken_language"),
                forced_modality=requested.modality if requested else None,
                template_id=self.forced_template,
            )
        except Exception as exc:
            log.exception("report generation failed; inserting the transcript")
            if self._window_dashboard_open():
                self.dashboard.post("error", f"Report generation failed: {exc}")
            self._bring_forward()
            self.tray.notify("Report failed",
                             "The transcript was kept and will be inserted instead.")
            return text

        if not draft.ok:
            # A draft that could not be built is not a reason to lose the
            # dictation: the doctor gets the transcript, and the reason.
            log.info("no report: %s", draft.reason)
            if self._window_dashboard_open():
                self.dashboard.post("error", f"{draft.reason} The transcript was kept.")
                self.dashboard.post("draft", None)
            self._bring_forward()
            self.last_error = f"{draft.reason} The transcript was kept."
            self.tray.notify("No report generated", f"{draft.reason} Inserting the transcript.")
            return text

        title = foreground_title(self._target) if self._target else ""

        def regenerate(template_id: str | None = None, exemplar_source: str | None = None):
            return radiology_engine.generate(text, study=draft.study,
                                             template_id=template_id,
                                             exemplar_source=exemplar_source,
                                             spoken=draft.spoken,
                                             spoken_language=draft.spoken_language,
                                             forced_modality=requested.modality if requested else None)

        # With the dashboard open, the draft goes there: it is already in front
        # of the doctor, with the patient and the format above it, and a modal
        # on top of it would be a second window asking the same question.
        self.current_draft = draft
        self.draft_version += 1
        self.last_error = None

        if self._dashboard_open():
            if self._window_dashboard_open():
                self.dashboard.post("draft", draft)
            # The page is already polling `current_draft`, set above, so it has
            # the report before this returns. Nothing is inserted anywhere: the
            # doctor reads, edits and finalises it where it appeared.
            self._bring_forward()
            self.tray.set_state(IDLE, "Draft ready in the dashboard")
            return None

        # Otherwise the modal, which is always shown. A structured report is a
        # document the doctor signs, and inserting one they have not read --
        # however well every check went -- is not a thing this tool does.
        return report_review.confirm(draft, regenerate=regenerate, target_title=title)

    def _maybe_review(self, text: str, result) -> str | None:
        flagged = result["needs_review"]
        low_confidence = result["confidence"] < self.min_confidence

        warning = None
        if low_confidence:
            # Never paste this on its own judgement. A transcript this uncertain
            # is usually the room rather than the doctor, and the words it
            # invents look like drug names.
            warning = (
                f"Low confidence ({result['confidence']:.2f}). This may be background "
                f"noise rather than speech - check every word before inserting."
            )
            log.warning("low confidence %.2f: %r", result["confidence"], text)
            if self.review_mode == "never":
                self.tray.notify(
                    "Discarded",
                    "The transcript was too uncertain to insert unchecked. "
                    "Set DESKTOP_REVIEW=flagged to confirm these instead.",
                )
                return None
        elif self.review_mode == "never":
            return text
        elif self.review_mode == "flagged" and not flagged:
            return text

        title = foreground_title(self._target) if self._target else ""
        return review.confirm(text, result["corrections"], title, warning)
