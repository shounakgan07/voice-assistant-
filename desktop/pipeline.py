"""The speech-to-text and correction pipeline, imported rather than called.

`server/` holds the only implementation of the two-tier Whisper wrapper and the
drug corrector, and this reuses it directly instead of reimplementing either.
A second copy of the correction rules is the failure this codebase can least
afford: a divergence in Python, sitting next to the original, would be
indefensible.

Importing rather than serving also removes the HTTP hop entirely: the desktop
tool hands `transcribe_final` the same float32 array it captured, with no WAV
encode, no multipart body and no localhost round-trip.
"""

from __future__ import annotations

import logging
import re
import sys
from pathlib import Path

if getattr(sys, "frozen", False):  # pragma: no cover - packaged build
    # PyInstaller collects server/ as top-level modules, so `config`, `stt` and
    # `corrector` are importable already. There is no directory to add, and the
    # sibling-layout guard below would reject a bundle that is laid out right.
    SERVER_DIR = Path(sys._MEIPASS)
else:
    SERVER_DIR = Path(__file__).resolve().parent.parent / "server"

    if not (SERVER_DIR / "stt.py").exists():  # pragma: no cover - install guard
        raise RuntimeError(f"expected the backend at {SERVER_DIR}; desktop/ must sit beside server/")

    # Ahead of anything else on the path: `config`, `stt` and `corrector` are
    # top-level modules inside server/, not a package, so they are only importable
    # with that directory on sys.path.
    if str(SERVER_DIR) not in sys.path:
        sys.path.insert(0, str(SERVER_DIR))

# config first, and on purpose. Importing it parses server/.env into the
# environment, which is where HF_HOME lives; huggingface_hub reads that at *its*
# import time, and stt pulls it in transitively. Import stt first and the model
# cache silently reverts to the default location on C:.
import config  # noqa: E402
import corrector  # noqa: E402
import stt  # noqa: E402

log = logging.getLogger("desktop.pipeline")

SAMPLE_RATE = config.SAMPLE_RATE


def warm() -> None:
    """Load the model before the first dictation rather than during it.

    Called on the worker thread at startup. The alternative is a cold load on
    the first press, where several seconds of silence after the hotkey reads as
    the tool having failed to start.

    Only the final model is wanted here. `stt.warmup()` loads the draft tier
    too, which exists to paint a live transcript for the web app -- there is no
    live display to feed on the desktop, so loading it would cost a second model
    in memory for nothing.
    """
    info = stt.info()["final"]
    log.info("loading %s (%s, %s)", info["model"], info["device"], info["compute_type"])
    stt._final.get()
    log.info("model ready")


def run(audio, language: str | None = None, translate: bool = False) -> dict:
    """Transcribe a complete recording and correct it.

    Mirrors POST /api/transcribe so the two entry points cannot drift in what
    they consider a finished dictation, plus `confidence` -- see below.

    With `translate`, the recording is decoded twice: once as spoken, and once
    into English. Both are kept and both are returned. Whisper's translate task
    emits English only, so a single pass would leave nothing to check the
    English against -- and a translated transcript is a model output, not a
    record of what the doctor said. Keeping the original is what lets the
    review window show the doctor their own words beside the English, which is
    the only way a mistranslation is catchable at all.

    The second pass is skipped when the speech was already English, which is
    the common case and costs nothing to detect: the first pass reports the
    language it decoded.
    """
    spoken = stt.transcribe_final(audio, language)

    result, original = spoken, None
    if translate and (spoken["language"] or "").lower() != "en":
        english = stt.transcribe_final(audio, spoken["language"], task="translate")
        # The English becomes the transcript everything downstream works on --
        # corrector, guards, report -- and the spoken text is carried alongside
        # rather than discarded.
        original = {
            "text": spoken["text"],
            "language": spoken["language"],
            "language_probability": spoken["language_probability"],
        }
        result = english
        log.info("translated %s -> en", spoken["language"])

    corrected = corrector.correct(result["text"], result["language"])
    return {
        "raw_transcript": result["text"],
        "transcript": corrected.text,
        "language": result["language"],
        "language_probability": result["language_probability"],
        "spoken_language": spoken["language"],
        "original_transcript": (original or {}).get("text"),
        "duration": result["duration"],
        "no_speech_prob": result["no_speech_prob"],
        "corrections": corrected.corrections,
        "needs_review": corrected.needs_review,
        "words": result["words"],
        "confidence": mean_confidence(result["words"]),
    }


def mean_confidence(words: list[dict]) -> float:
    """Average per-word probability, as a "should anyone look at this" signal.

    The desktop path has no live display and no doctor watching the transcript
    appear, so it needs its own way to tell a good transcription from a bad one.
    Loudness cannot do it: measured here, a clean dictation and a badly degraded
    one came in at 0.106 and 0.074 RMS, close enough to be useless. Word
    confidence separates them -- 0.85 against 0.38 -- because Whisper knows
    perfectly well when it is guessing, and says so per word.

    What it is guarding against is a *misheard* drug rather than an invented
    one. Dictating over a second voice produced "Cephalon Automorphine,
    Metamorphine 500 mg": words nobody said, shaped exactly like drug names,
    which is the one input the corrector is built to snap onto the real thing.
    It scored 0.38 and was held for confirmation.
    """
    probabilities = [w["probability"] for w in words]
    if not probabilities:
        return 0.0
    return sum(probabilities) / len(probabilities)


# Whisper's documented output when handed something that is not speech, drawn
# from the subtitle corpora it was trained on. These arrive *confidently* -- the
# confidence gate above would pass them -- so they are named outright instead.
#
# Insurance rather than a measured failure: with `vad_filter` on, generated
# silence and noise transcribe to the empty string here, so nothing should reach
# this list. It costs one set lookup to be wrong about that.
_HALLUCINATIONS = {
    "thank you", "thank you very much", "thanks", "thanks for watching",
    "thank you for watching", "please subscribe", "like and subscribe",
    "subtitles by the amaraorg community", "subtitles by amaraorg",
    "you", "bye", "bye bye", "okay", "ok", "so", "music", "applause",
    "silence", "the end", "outro", "intro",
}


def is_hallucination(text: str) -> bool:
    """True when the whole transcript is a known artefact rather than speech.

    Deliberately narrow: it only fires when the *entire* transcript is one of
    these and is short. A doctor who ends a real note with "thank you" keeps it
    -- the phrase is only suspicious when it is the only thing that came back
    from a recording that was supposed to be a consultation.
    """
    normalised = re.sub(r"[^\w\s]", "", text).lower()
    normalised = re.sub(r"\s+", " ", normalised).strip()
    if not normalised:
        return True
    if len(normalised.split()) > 6:
        return False
    return normalised in _HALLUCINATIONS


def describe() -> str:
    """One line for the tray tooltip."""
    info = stt.info()["final"]
    return f"{info['model']} on {info['device']} - {corrector.backend_info()['drugs']} drugs"
