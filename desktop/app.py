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

from . import audio, inject, pipeline, refine, review
from .keys import ChordListener, ChordSpec
from .overlay import Overlay
from .tray import Tray
from .win32 import foreground_title

log = logging.getLogger("desktop.app")

IDLE, RECORDING, WORKING = "idle", "recording", "busy"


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

        self.state = IDLE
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
        )
        self.listener = ChordListener(self.hotkey, self.toggle)
        self._worker = threading.Thread(target=self._run_worker, name="dictation", daemon=True)

    # -- lifecycle ---------------------------------------------------------

    def run(self) -> None:
        self._worker.start()
        self.listener.start()
        try:
            self.tray.run()   # blocks, pumping the message loop
        finally:
            self.listener.stop()

    def _shutdown(self) -> None:
        self._jobs.put(("quit", None))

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
        self.tray.set_state(RECORDING, f"Recording - {self.hotkey.label()} to stop")
        self.overlay.show(RECORDING)

    # -- worker ------------------------------------------------------------

    def _run_worker(self) -> None:
        try:
            pipeline.warm()
            refine.warm()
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
            elif kind == "stop":
                try:
                    self._finish_recording()
                except Exception as exc:
                    log.exception("dictation failed")
                    self.tray.notify("Dictation failed", str(exc))
                finally:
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

        result = pipeline.run(clip, self.language)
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
