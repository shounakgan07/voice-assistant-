"""Live dictation session state and the commit policy behind it.

The problem this solves: re-transcribing a growing audio buffer produces a
different hypothesis every pass, so naively displaying the latest one makes
text visibly rewrite itself while the doctor is still talking. Words appear,
change, and vanish. It is unreadable, and worse, it invites the doctor to react
to text the model is about to retract.

LocalAgreement-2 (Macháček et al., whisper_streaming) fixes it: run the model
repeatedly and treat the longest common *prefix* of two consecutive hypotheses
as settled. Two independent passes agreeing on a prefix is good evidence it is
stable, so that prefix is committed and never redrawn. Only the unstable tail
past it is allowed to churn, and the UI renders it greyed.

None of this text is authoritative. Committed here means "stopped flickering",
not "correct". When the doctor stops, stt.transcribe_final re-transcribes the
complete recording with beam search and vocabulary priming, and that result
replaces everything this file produced.
"""

import logging
import time
import uuid

import numpy as np

import config
import stt

log = logging.getLogger(__name__)


def _longest_common_prefix(a: list[str], b: list[str]) -> list[str]:
    out: list[str] = []
    for x, y in zip(a, b):
        if x != y:
            break
        out.append(x)
    return out


class DictationSession:
    """Audio buffer plus incremental-transcript state for one dictation."""

    def __init__(self, language: str | None = None):
        self.id = uuid.uuid4().hex[:12]
        self.started_at = time.monotonic()

        # Everything ever received, kept for the final pass. This is the
        # recording of record; the rolling window below is scratch space.
        self._full: list[np.ndarray] = []
        self._full_samples = 0

        # Rolling window handed to the draft model.
        self._window = np.zeros(0, dtype=np.float32)

        # Text from windows already trimmed away. Never revisited.
        self._frozen = ""
        self._committed: list[str] = []
        self._previous: list[str] = []

        self.language = language
        self.language_pinned = bool(language)
        self._last_draft_at = 0.0
        self._draft_running = False
        self.closed = False

    # -- audio in ---------------------------------------------------------

    def add_audio(self, pcm: np.ndarray) -> None:
        """Append a frame of float32 mono PCM at config.SAMPLE_RATE."""
        if self.closed or pcm.size == 0:
            return
        if pcm.dtype != np.float32:
            pcm = pcm.astype(np.float32)

        if self.duration_s >= config.MAX_RECORDING_S:
            log.warning("session %s hit MAX_RECORDING_S; ignoring further audio", self.id)
            return

        self._full.append(pcm)
        self._full_samples += pcm.size
        self._window = np.concatenate([self._window, pcm])

    @property
    def duration_s(self) -> float:
        return self._full_samples / config.SAMPLE_RATE

    @property
    def window_s(self) -> float:
        return self._window.size / config.SAMPLE_RATE

    # -- draft pass -------------------------------------------------------

    def should_run_draft(self) -> bool:
        """Whether enough time and audio have accumulated for another pass.

        Skips rather than queues when a pass is already running. On CPU a draft
        pass can take longer than DRAFT_INTERVAL_S, and queueing would put the
        session progressively further behind the speaker with no way to recover.
        Dropping a tick keeps the display near-live at the cost of granularity.
        """
        if self.closed or self._draft_running or not config.DRAFT_ENABLED:
            return False
        if self.window_s < 1.0:
            return False
        return (time.monotonic() - self._last_draft_at) >= config.DRAFT_INTERVAL_S

    def run_draft(self) -> dict | None:
        """Transcribe the window and apply the agreement policy.

        Returns the display state, or None if the pass was skipped. Blocking:
        callers should run it off the event loop.
        """
        if not self.should_run_draft():
            return None

        self._draft_running = True
        try:
            window = self._window.copy()

            if not self.language_pinned and window.size >= int(2.0 * config.SAMPLE_RATE):
                detected, probability = stt.detect_language(window)
                self.language = detected
                if config.PIN_LANGUAGE_AFTER_DETECT and window.size >= int(
                    config.LANGUAGE_DETECT_WINDOW_S * config.SAMPLE_RATE
                ):
                    self.language_pinned = True
                log.info(
                    "session %s language=%s p=%.2f pinned=%s",
                    self.id, detected, probability, self.language_pinned,
                )

            text = stt.transcribe_draft(window, self.language)
            self._last_draft_at = time.monotonic()

            hypothesis = text.split()
            common = _longest_common_prefix(self._previous, hypothesis)
            self._previous = hypothesis

            # Only ever extend, and only along the text already committed.
            #
            # Both halves of that condition are load-bearing. Checking length
            # alone is not enough: two passes can agree on a *longer* prefix
            # that contradicts settled words, so "patient has fever" (3 words,
            # committed) is replaced by "patient had fevers and cough" (5
            # words) and the display silently rewrites text the doctor already
            # read. Requiring the new prefix to start with the current one
            # makes committed words genuinely immutable.
            if len(common) > len(self._committed) and common[: len(self._committed)] == self._committed:
                self._committed = common

            tentative = hypothesis[len(self._committed):]
            self._maybe_trim_window()

            return self.snapshot(tentative)
        except Exception:
            log.exception("draft pass failed for session %s", self.id)
            return None
        finally:
            self._draft_running = False

    def _maybe_trim_window(self) -> None:
        """Bound the rolling window so draft latency stays flat.

        Without word timestamps there is no exact mapping from committed words
        back to a sample offset, so the whole window is retired at once: its
        committed text moves into the frozen prefix and the agreement state
        resets. Some accuracy is lost at the seam, which is acceptable because
        the final pass re-transcribes the complete audio from scratch.
        """
        if self.window_s <= config.DRAFT_WINDOW_S:
            return

        if self._committed:
            self._frozen = (self._frozen + " " + " ".join(self._committed)).strip()
        self._committed = []
        self._previous = []
        self._window = np.zeros(0, dtype=np.float32)
        log.debug("session %s trimmed rolling window at %.1fs", self.id, self.duration_s)

    def snapshot(self, tentative: list[str] | None = None) -> dict:
        if tentative is None:
            tentative = self._previous[len(self._committed):]
        committed = (self._frozen + " " + " ".join(self._committed)).strip()
        return {
            "type": "draft",
            "session_id": self.id,
            "committed": committed,
            "tentative": " ".join(tentative),
            "language": self.language,
            "duration_s": round(self.duration_s, 1),
        }

    # -- final pass -------------------------------------------------------

    def full_audio(self) -> np.ndarray:
        if not self._full:
            return np.zeros(0, dtype=np.float32)
        return np.concatenate(self._full)

    def close(self) -> None:
        self.closed = True

    def release(self) -> None:
        """Drop audio once the final transcript exists.

        Dictated clinical audio is not kept a moment longer than the pipeline
        needs it — nothing is written to disk at any point, and the in-memory
        copy goes as soon as the transcript is produced.
        """
        self._full = []
        self._window = np.zeros(0, dtype=np.float32)
        self._full_samples = 0


# --------------------------------------------------------------------------
# PCM decoding
# --------------------------------------------------------------------------

def pcm16_to_float32(data: bytes) -> np.ndarray:
    """Decode little-endian int16 PCM into the float32 [-1, 1] Whisper expects.

    The browser sends Int16 rather than Float32 to halve WebSocket bandwidth;
    at 16 kHz mono that is 32 KB/s instead of 64 KB/s.
    """
    if not data:
        return np.zeros(0, dtype=np.float32)
    samples = np.frombuffer(data, dtype="<i2")
    return (samples.astype(np.float32) / 32768.0).copy()
