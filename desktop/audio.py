"""Microphone capture, in the format the model already expects.

`stt.transcribe_final` takes float32 PCM at 16 kHz, mono, in [-1, 1] -- the
contract the browser meets by downsampling in an AudioWorklet. PortAudio can be
asked for exactly that, so the desktop path has no resampling step and no WAV
encode: the array handed to Whisper is the array that came off the device.
"""

from __future__ import annotations

import logging
import threading

import numpy as np
import sounddevice as sd

from .pipeline import SAMPLE_RATE

log = logging.getLogger("desktop.audio")


class RecordingTooLong(Exception):
    """Raised when a dictation hits the cap, so the caller can still keep the audio."""


class Recorder:
    """Accumulates microphone input until asked to stop.

    Blocks are appended under a lock rather than written into a preallocated
    buffer: a consultation note has no known length, and a fixed buffer would
    either waste memory or truncate the end of a long dictation, which is the
    half most likely to hold the prescription.
    """

    def __init__(self, max_seconds: int = 600, device=None):
        self.max_seconds = max_seconds
        self.device = device
        self._blocks: list[np.ndarray] = []
        self._lock = threading.Lock()
        self._stream: sd.InputStream | None = None
        self._peak = 0.0
        self._level = 0.0
        self._overflowed = False
        self._paused = False

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        with self._lock:
            self._blocks = []
            self._peak = 0.0
            self._overflowed = False
            self._paused = False

        self._stream = sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=1,
            dtype="float32",
            device=self.device,
            callback=self._on_block,
        )
        self._stream.start()
        log.info("recording (device=%s)", self._stream.device)

    def stop(self) -> np.ndarray:
        """Close the device and return everything captured."""
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
            finally:
                stream.close()

        with self._lock:
            blocks = self._blocks
            self._blocks = []

        if not blocks:
            return np.zeros(0, dtype="float32")
        audio = np.concatenate(blocks)
        log.info("captured %.1fs, peak %.3f", len(audio) / SAMPLE_RATE, self._peak)
        return audio

    def cancel(self) -> None:
        self.stop()

    def pause(self) -> None:
        """Stop collecting, without closing the device.

        The stream stays open and its blocks are dropped on the floor. Closing
        it would be tidier and is the wrong trade: re-opening takes a moment,
        can pick a different device if the default changed while paused, and
        loses the first fraction of a second of speech when it comes back --
        which is where the doctor's first word is.

        The audio spoken while paused is discarded rather than kept and
        skipped. A pause means "do not record this", and the interruption a
        radiologist pauses for is usually someone else in the room.
        """
        with self._lock:
            self._paused = True
        self._level = 0.0
        log.info("recording paused at %.1fs", self.seconds)

    def resume(self) -> None:
        with self._lock:
            self._paused = False
        log.info("recording resumed at %.1fs", self.seconds)

    # -- state -------------------------------------------------------------

    @property
    def recording(self) -> bool:
        return self._stream is not None

    @property
    def paused(self) -> bool:
        return self._paused

    @property
    def seconds(self) -> float:
        with self._lock:
            return sum(len(b) for b in self._blocks) / SAMPLE_RATE

    @property
    def peak(self) -> float:
        return self._peak

    @property
    def level(self) -> float:
        """RMS of the most recent block, for the on-screen meter.

        Deliberately not `peak`, which is the running maximum for the whole
        recording and therefore only ever climbs -- a meter driven by it would
        rise once and then sit still. Read without the lock: it is a single
        float written by the device callback, and a meter reading one block
        late is not worth contending with the audio thread over.
        """
        return self._level

    @property
    def overflowed(self) -> bool:
        return self._overflowed

    # -- device callback ---------------------------------------------------

    def _on_block(self, indata, frames, time_info, status):
        if status:
            # Dropped frames are worth a line but not worth aborting a note
            # over: a gap in the audio degrades the transcript, losing the
            # recording loses the consultation.
            log.warning("input stream status: %s", status)

        block = indata[:, 0].copy()
        with self._lock:
            if self._paused:
                # Dropped here rather than at the caller, so `seconds` and the
                # meter both stop moving on their own and nothing downstream
                # has to know that pausing exists.
                self._level = 0.0
                return
            self._blocks.append(block)
            total = sum(len(b) for b in self._blocks)
        peak = float(np.abs(block).max()) if block.size else 0.0
        if peak > self._peak:
            self._peak = peak
        self._level = (
            float(np.sqrt(np.mean(block.astype("float64") ** 2))) if block.size else 0.0
        )
        if total >= self.max_seconds * SAMPLE_RATE:
            self._overflowed = True


def is_silent(audio: np.ndarray, threshold: float = 0.004) -> bool:
    """True when nothing was said.

    Whisper will hallucinate confident sentences out of silence -- "Thank you."
    and subtitle credits are the classic outputs -- and a hallucinated sentence
    typed into a clinical record is exactly the failure this codebase is built
    to avoid. Cheaper to refuse than to correct.
    """
    if audio.size == 0:
        return True
    return float(np.sqrt(np.mean(audio.astype("float64") ** 2))) < threshold
