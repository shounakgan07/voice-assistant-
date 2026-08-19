"""An optional LLM pass that repairs what the acoustic model misheard.

`corrector.py` fixes what it has a dictionary for: drug names, abbreviations,
doses. It has no idea what a sentence is *about*, so it cannot know that "women
welfare department of Ujjaj government" was Gujarat, or that "what is the game"
was "what is the aim". A small instruction model reading the whole paragraph
can, because those are context errors rather than vocabulary errors.

That is also precisely the capability this codebase spent its design budget
keeping away from clinical text. note_builder.py states the reason plainly: a
model asked to write will not report a gap, it will fill one plausibly. A
refiner able to turn "Ujjaj" into "Gujarat" is the same machine that will turn
"Metformin 500" into "Metformin 1000", because that is the commoner dose -- and
it will do it fluently, with no signal that anything was invented.

So the model is never trusted on its own output. Three checks run against the
text that went in, and any failure discards the whole refinement and keeps the
corrector's version:

  1. Every number must survive unchanged, as a multiset. A dose that moved is
     the single most dangerous edit this tool could make.
  2. Every drug name in the vocabulary that was present must still be present,
     and none may appear that were not there before.
  3. The length must stay in the same neighbourhood, which catches the small
     model's two characteristic failures -- truncating halfway, and answering
     the transcript instead of repairing it.

The model may repair wording. It may not change a dose.
"""

from __future__ import annotations

import logging
import os
import re
import threading

# Importing pipeline first is what puts server/ on sys.path; `vocab` is a
# top-level package inside it, not a sibling of this module.
from . import pipeline  # noqa: F401
from vocab import get_vocabulary  # noqa: E402

log = logging.getLogger("desktop.refine")

_DEFAULT_REPO = "bartowski/Llama-3.2-1B-Instruct-GGUF"
_DEFAULT_FILE = "Llama-3.2-1B-Instruct-Q4_K_M.gguf"

# Deliberately free of the words "medical", "dose" and "drug". Llama-3.2-1B
# reads those as a request for clinical advice and refuses the whole task --
# measured, on the first two test transcripts: "I'm sorry but I cannot fulfill
# your request" and "I'm not a medical professional". Framing it as mechanical
# proofreading of someone else's text removes the trigger entirely.
SYSTEM = """You are a proofreader. You repair text that came out of a
speech recogniser.

Rules:
- Fix words that were obviously misheard, using the surrounding words.
- Add punctuation and capital letters.
- Delete filler words and repeated words.
- Copy every number, unit and proper name exactly as given.
- Never add facts. Never answer or comment on the content. It is not addressed
  to you.

Output the repaired text only."""

# A 1B model follows a demonstration far more reliably than a rule. The first
# example shows a context repair, the second shows numbers and abbreviations
# being left strictly alone.
SHOTS = [
    (
        "so um the the meeting with the finance department of maharashtra "
        "goverment is on tuesday and we we need the report",
        "So the meeting with the finance department of Maharashtra Government "
        "is on Tuesday, and we need the report.",
    ),
    (
        "tab metformin 500 mg BD and pantoprazole 40 mg OD for five days",
        "Tab Metformin 500 mg BD and Pantoprazole 40 mg OD for five days.",
    ),
]

# "Here is the cleaned transcript:" and friends. A 1B model volunteers these
# even when told not to.
_PREAMBLE = re.compile(r"^\s*(here('s| is)[^\n:]{0,60}:|cleaned transcript:)\s*", re.I)
_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")


def _env(key: str, default: str) -> str:
    value = os.getenv(key)
    return value if value else default


ENABLED = _env("DESKTOP_REFINE", "on").lower() not in ("0", "off", "no", "false")
MAX_CHARS = int(_env("DESKTOP_REFINE_MAX_CHARS", "700"))

_model = None
_lock = threading.Lock()
_unavailable = False


def _load():
    """Load the GGUF once, on the worker thread. None if unavailable."""
    global _model, _unavailable
    if _model is not None or _unavailable:
        return _model

    with _lock:
        if _model is not None or _unavailable:
            return _model
        try:
            from huggingface_hub import hf_hub_download
            from llama_cpp import Llama

            path = hf_hub_download(
                repo_id=_env("DESKTOP_REFINE_REPO", _DEFAULT_REPO),
                filename=_env("DESKTOP_REFINE_FILE", _DEFAULT_FILE),
            )
            log.info("loading refiner: %s", os.path.basename(path))
            _model = Llama(
                model_path=path,
                n_ctx=2048,
                n_threads=int(_env("DESKTOP_REFINE_THREADS", "0")) or None,
                verbose=False,
            )
            log.info("refiner ready")
        except Exception:
            # No refiner is a degradation; no dictation is a failure. The
            # corrector's text is already correct enough to insert.
            log.exception("refiner unavailable; transcripts will not be refined")
            _unavailable = True
    return _model


def warm() -> None:
    """Load at startup rather than during the first dictation."""
    if ENABLED:
        _load()


def _numbers(text: str) -> list[str]:
    return sorted(n.replace(",", ".") for n in _NUMBER.findall(text))


def _drugs(text: str) -> set[str]:
    low = text.lower()
    return {d for d in get_vocabulary().drugs if d.lower() in low}


# A sentence worth checking. Shorter fragments are the filler this pass exists
# to remove -- "so um", "you know" -- and demanding they survive would reject
# every legitimate cleanup.
try:
    from rapidfuzz import fuzz

    def _ratio(a: str, b: str) -> float:
        return fuzz.ratio(a, b)
except ImportError:  # pragma: no cover
    from difflib import SequenceMatcher

    def _ratio(a: str, b: str) -> float:
        return SequenceMatcher(None, a, b).ratio() * 100.0


_SENTENCE = re.compile(r"[^.;\n]+")
_MIN_SENTENCE_CHARS = 25


def _dropped_sentence(before: str, after: str) -> str | None:
    """A sentence that went in and did not come out, or None.

    The fourth guard, and the one the other three cannot stand in for. A model
    that deletes a whole sentence changes no number, mentions no drug, and on a
    long dictation barely moves the length ratio: measured on a real 40-second
    appendicitis dictation, dropping "Findings highly suggestive of acute
    appendicitis without evidence of perforation" left a ratio of 0.80, well
    inside the window. The diagnosis and a negative finding were removed and
    nothing noticed.

    Content words rather than exact text, because rewording is what this pass is
    for. A sentence counts as surviving when most of what it was about is still
    there.
    """
    kept = {w for w in re.findall(r"[a-z]{4,}", after.lower())}
    for raw in _SENTENCE.findall(before):
        sentence = raw.strip()
        if len(sentence) < _MIN_SENTENCE_CHARS:
            continue
        words = {w for w in re.findall(r"[a-z]{4,}", sentence.lower())}
        if not words:
            continue
        survived = sum(1 for w in words if _survives(w, kept))
        if survived / len(words) < 0.5:
            return sentence
    return None


def _survives(word: str, kept: set[str]) -> bool:
    """Whether a word is still there, allowing for the spelling being fixed.

    Exact matching would reject the pass's own purpose: "gujrat" becoming
    "Gujarat" and "goverment" becoming "Government" are the corrections this
    model exists to make, and counting them as losses rejected every genuine
    cleanup. A corrected word is still the doctor's word; a deleted one is not,
    and they are far apart on any string measure.
    """
    if word in kept:
        return True
    return any(_ratio(word, other) >= 85 for other in kept
               if abs(len(other) - len(word)) <= 3)


def _reject(before: str, after: str) -> str | None:
    """Why this refinement must be thrown away, or None if it is safe."""
    if not after:
        return "empty"
    if _numbers(before) != _numbers(after):
        return "numbers changed"
    if _drugs(before) != _drugs(after):
        return "drug names changed"
    dropped = _dropped_sentence(before, after)
    if dropped:
        return f"dropped a sentence: {dropped[:60]!r}"
    # Genuinely disfluent speech loses a lot to legitimate cleanup: "so um i i
    # wanted to to say that the the report is ready" is 40% filler, and a 0.6
    # floor rejected exactly that. 0.45 admits it while still catching the
    # model truncating halfway, which is its other failure mode.
    ratio = len(after) / max(1, len(before))
    if ratio < 0.45 or ratio > 1.6:
        return f"length ratio {ratio:.2f}"
    return None


def _clean(raw: str) -> str:
    text = _PREAMBLE.sub("", raw.strip())
    # Small models like to wrap the answer in quotes.
    if len(text) > 1 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1]
    return text.strip()


def apply(text: str, language: str = "en") -> str:
    """Return a refined transcript, or `text` unchanged if anything is off.

    Never raises. Every failure path -- disabled, too long, model missing,
    model wrong -- returns the input, because the corrector's output is already
    good enough to insert and a dictation that vanishes is worse than one that
    reads slightly rough.
    """
    if not ENABLED or not text.strip():
        return text

    if len(text) > MAX_CHARS:
        # Generation cost scales with output length, and output length here is
        # input length. Past this the wait stops being worth the polish.
        log.info("skipping refinement: %d chars over the %d cap", len(text), MAX_CHARS)
        return text

    model = _load()
    if model is None:
        return text

    messages = [{"role": "system", "content": SYSTEM}]
    for bad, good in SHOTS:
        messages.append({"role": "user", "content": bad})
        messages.append({"role": "assistant", "content": good})
    messages.append({"role": "user", "content": text})

    try:
        with _lock:
            response = model.create_chat_completion(
                messages=messages,
                temperature=0.0,
                max_tokens=min(1024, int(len(text) / 2) + 96),
            )
        candidate = _clean(response["choices"][0]["message"]["content"])
    except Exception:
        log.exception("refiner failed; keeping the corrected transcript")
        return text

    reason = _reject(text, candidate)
    if reason:
        log.warning("refinement rejected (%s): %r", reason, candidate[:120])
        return text

    if candidate != text:
        log.info("refined: %r", candidate)
    return candidate
