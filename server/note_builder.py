"""Turns a corrected transcript into a structured SOAP note.

This is the only component in the pipeline that is allowed to reorganise the
doctor's words, and it is the one with the most dangerous failure mode. A small
model asked to write a clinical note will not say "the transcript does not
mention vitals" -- it will write plausible vitals, because plausible text is
what it is trained to produce. Invented findings in a medical record are worse
than no record.

Three things constrain that:

  1. The prompt permits reorganisation only, never inference, and gives the
     model an explicit place to put gaps (`not_captured`) so omitting is an
     available action rather than a failure.
  2. Output is JSON against a fixed schema, so a rambling answer fails loudly
     at parse time instead of silently becoming the note.
  3. Every medication the model emits is checked back against the transcript.
     A drug that does not appear in what the doctor actually said is flagged,
     regardless of how confident the model was.

Guard 3 is the important one. The first two shape the model's behaviour; only
the third detects when shaping failed.
"""

import json
import logging
import re

import config
from vocab.phonetics import normalize_for_match, phonetic_key

log = logging.getLogger(__name__)

try:
    from rapidfuzz import fuzz

    def _ratio(a: str, b: str) -> float:
        return fuzz.ratio(a, b)
except ImportError:  # pragma: no cover
    from difflib import SequenceMatcher

    def _ratio(a: str, b: str) -> float:
        return SequenceMatcher(None, a, b).ratio() * 100.0


SOAP_KEYS = ("subjective", "objective", "assessment", "plan")

_SYSTEM_PROMPT = """You are a clinical scribe. You convert a doctor's dictated transcript into a structured SOAP note.

ABSOLUTE RULE: You may only reorganise information that is present in the transcript. You must never add, infer, complete, or guess any clinical detail. If the doctor did not say it, it does not go in the note.

This includes: do not invent vital signs, do not infer a diagnosis the doctor did not state, do not add examination findings that were not mentioned, do not complete a partial drug order, do not add standard advice the doctor did not give.

If a SOAP section has nothing in the transcript, return an empty string for it. Empty is correct. Never fill a section to make the note look complete.

Return ONLY a JSON object, no prose before or after, with exactly these keys:

{
  "subjective": "what the patient reports: complaints, history, duration",
  "objective": "examination findings and measured values, only as stated",
  "assessment": "the diagnosis, only if the doctor stated one",
  "plan": "management, advice, follow-up, investigations",
  "medications": [
    {
      "drug": "name exactly as it appears in the transcript",
      "strength": "e.g. 500 mg, or empty string",
      "form": "Tab/Cap/Syp/Inj, or empty string",
      "route": "PO/IV/IM, or empty string",
      "frequency": "OD/BD/TDS/QID/HS/SOS, or empty string",
      "duration": "e.g. 5 days, or empty string",
      "instructions": "e.g. after food, or empty string"
    }
  ],
  "not_captured": ["list anything the transcript left ambiguous or incomplete"]
}"""

_LANGUAGE_CLAUSE = {
    "en": (
        "Write the note in English even if the transcript is in Hindi or Marathi. "
        "Translate the clinical content faithfully; do not embellish it during translation. "
        "Keep all drug names in Latin script."
    ),
    "same": (
        "Write the note in the same language the doctor dictated in. "
        "Keep all drug names in Latin script regardless."
    ),
}


class NoteBuilderUnavailable(RuntimeError):
    """Raised when the LLM backend cannot be reached."""


def _language_clause() -> str:
    return _LANGUAGE_CLAUSE.get(config.NOTE_LANGUAGE, _LANGUAGE_CLAUSE["en"])


def _extract_json(raw: str) -> dict:
    """Pull a JSON object out of a model response.

    Small instruct models wrap JSON in prose or fences despite being told not
    to, so the braces are located rather than trusting the whole string to
    parse. A response with no object at all is an error, not something to
    paper over with a default note.
    """
    text = raw.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.MULTILINE).strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError(f"no JSON object in model response: {raw[:200]!r}")
    return json.loads(text[start:end + 1])


def _mentioned_in(name: str, transcript: str) -> bool:
    """Whether a drug name genuinely appears in the transcript.

    Compared on the phonetic skeleton as well as the literal string, so a
    legitimate normalisation by the model ("amoxycillin" -> "Amoxicillin")
    still counts as present while a wholly invented drug does not.
    """
    if not name:
        return False
    haystack = normalize_for_match(transcript)
    needle = normalize_for_match(name)
    if not needle:
        return False
    if needle in haystack:
        return True

    needle_key = phonetic_key(name)
    if len(needle_key) < 3:
        return False
    return any(
        _ratio(needle_key, phonetic_key(word)) >= 90
        for word in haystack.split()
        if len(word) >= 4
    )


def _verify(note: dict, transcript: str) -> list[dict]:
    """Flag medications the transcript does not support.

    The deterministic backstop behind the prompt. A model that has been told
    not to invent drugs and does so anyway gives no signal that it happened --
    the fabricated entry looks exactly like a real one. Checking each name
    against the source text is the only thing here that can actually catch it.
    """
    unsupported = []
    for med in note.get("medications", []):
        if not isinstance(med, dict):
            continue
        drug = str(med.get("drug", "")).strip()
        if drug and not _mentioned_in(drug, transcript):
            log.warning("note references a drug absent from the transcript: %r", drug)
            unsupported.append(med)
    return unsupported


def _coerce(note: dict) -> dict:
    """Normalise the model's output to the schema, tolerating shape drift."""
    out: dict = {k: "" for k in SOAP_KEYS}
    for key in SOAP_KEYS:
        value = note.get(key, "")
        out[key] = value.strip() if isinstance(value, str) else str(value or "")

    medications = []
    for med in note.get("medications") or []:
        if not isinstance(med, dict):
            continue
        medications.append({
            field: str(med.get(field, "") or "").strip()
            for field in ("drug", "strength", "form", "route", "frequency", "duration", "instructions")
        })
    out["medications"] = medications

    not_captured = note.get("not_captured") or []
    if isinstance(not_captured, str):
        not_captured = [not_captured]
    out["not_captured"] = [str(x).strip() for x in not_captured if str(x).strip()]
    return out


def build_note(transcript: str, language: str = "en") -> dict:
    """Structure a transcript into a SOAP note.

    Returns the note plus verification metadata. Raises NoteBuilderUnavailable
    if the LLM backend is unreachable, so the caller can surface "the note
    could not be generated" rather than an empty note that reads like the
    consultation had no content.
    """
    if not transcript or not transcript.strip():
        return {
            **{k: "" for k in SOAP_KEYS},
            "medications": [], "not_captured": [], "unsupported_medications": [],
            "model": None, "verified": True,
        }

    if not config.LLM_ENABLED:
        raise NoteBuilderUnavailable("LLM_ENABLED is false")

    try:
        import ollama
    except ImportError as exc:
        raise NoteBuilderUnavailable("the `ollama` package is not installed") from exc

    client = ollama.Client(host=config.LLM_HOST, timeout=config.LLM_TIMEOUT_S)
    system = f"{_SYSTEM_PROMPT}\n\n{_language_clause()}"
    user = f"Dictated transcript (language: {language}):\n\n{transcript}"

    try:
        response = client.chat(
            model=config.LLM_MODEL,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            # Greedy. A clinical note is a transcription task, not a creative
            # one; sampling here buys variation nobody wants.
            options={
                "temperature": config.LLM_TEMPERATURE,
                "num_predict": config.LLM_NUM_PREDICT,
            },
            format="json",
        )
    except Exception as exc:
        raise NoteBuilderUnavailable(
            f"could not reach Ollama at {config.LLM_HOST} (model {config.LLM_MODEL}): {exc}"
        ) from exc

    raw = response["message"]["content"]
    try:
        note = _coerce(_extract_json(raw))
    except (ValueError, json.JSONDecodeError) as exc:
        log.error("unparseable note from %s: %s", config.LLM_MODEL, exc)
        raise NoteBuilderUnavailable(f"model returned unparseable output: {exc}") from exc

    unsupported = _verify(note, transcript)
    note["unsupported_medications"] = unsupported
    note["verified"] = not unsupported
    note["model"] = config.LLM_MODEL
    return note


def health() -> dict:
    """Whether the note builder can actually run, without generating a note."""
    if not config.LLM_ENABLED:
        return {"available": False, "reason": "LLM_ENABLED is false"}
    try:
        import ollama
    except ImportError:
        return {"available": False, "reason": "the `ollama` package is not installed"}

    try:
        client = ollama.Client(host=config.LLM_HOST, timeout=5.0)
        models = [m.get("model") or m.get("name") for m in client.list().get("models", [])]
    except Exception as exc:
        return {"available": False, "reason": f"cannot reach Ollama at {config.LLM_HOST}: {exc}"}

    wanted = config.LLM_MODEL
    present = any(m and m.split(":")[0] == wanted.split(":")[0] for m in models)
    return {
        "available": present,
        "model": wanted,
        "installed_models": models,
        "reason": None if present else f"model {wanted} is not pulled (run: ollama pull {wanted})",
    }
