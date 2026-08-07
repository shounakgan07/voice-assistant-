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
from llm_provider import LLMUnavailable, get_provider
from llm_provider import health as provider_health
from vocab.phonetics import normalize_for_match, phonetic_key

log = logging.getLogger(__name__)

_STRING = {"type": "string"}

# Passed to the backend for constrained decoding where supported. On llama.cpp
# this compiles to a GBNF grammar and the shape becomes unreachable to violate;
# on Ollama it is advisory and _coerce still does the work.
NOTE_SCHEMA = {
    "type": "object",
    "properties": {
        "subjective": _STRING,
        "objective": _STRING,
        "assessment": _STRING,
        "plan": _STRING,
        "medications": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "drug": _STRING,
                    "strength": _STRING,
                    "form": _STRING,
                    "route": _STRING,
                    "frequency": _STRING,
                    "duration": _STRING,
                    "instructions": _STRING,
                },
                "required": ["drug", "strength", "form", "route", "frequency", "duration", "instructions"],
            },
        },
        "not_captured": {"type": "array", "items": _STRING},
    },
    "required": ["subjective", "objective", "assessment", "plan", "medications", "not_captured"],
}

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


# Kept as the name main.py catches; the provider layer raises the same class.
NoteBuilderUnavailable = LLMUnavailable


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


def _verify_narrative(note: dict, transcript: str) -> list[dict]:
    """Flag clinical findings in the prose that the transcript does not contain.

    Added after a measured failure, not in anticipation of one. Given a bare
    prescription with no history at all, Qwen2.5-3B wrote "cough, fever" into
    the Subjective section, left not_captured empty, and passed verification —
    because the original check only looked at the medications array.

    Narrative fabrication is the more likely failure of the two: a drug name is
    a specific token the model has little reason to invent, whereas prose
    sections invite it to write something clinically plausible rather than
    leave a section blank.

    Terms are drawn from the recognition vocabulary, so this detects invented
    symptoms and findings. It cannot detect an invented free-text phrase that
    uses no vocabulary term — it narrows the failure surface rather than
    closing it, which is why the UI still asks the doctor to read every field.
    """
    from vocab import get_vocabulary

    haystack = normalize_for_match(transcript)
    haystack_words = set(haystack.split())
    findings = []

    clinical_terms = [
        t for t in get_vocabulary().recognition_only
        if t.isascii() and 3 < len(t) < 40
    ]

    for section in SOAP_KEYS:
        text = note.get(section) or ""
        if not text.strip():
            continue
        section_norm = normalize_for_match(text)

        for term in clinical_terms:
            term_norm = normalize_for_match(term)
            if not term_norm or term_norm not in section_norm:
                continue
            # Present in the note. Is it in what the doctor said?
            if term_norm in haystack:
                continue

            if " " in term_norm:
                # Multi-word findings are compared word-wise, not as a literal
                # substring. A note condenses what was said — the doctor's
                # "throat is congested" becomes "throat congested" — and exact
                # matching flags that faithful rewording as fabricated. Every
                # word still has to be present, so a genuinely invented finding
                # is caught.
                if all(word in haystack_words for word in term_norm.split()):
                    continue
            elif any(_ratio(term_norm, word) >= 88 for word in haystack_words if len(word) > 3):
                # A single word may have been said in another inflection.
                continue

            findings.append({"section": section, "term": term})

    # One entry per section/term; long vocabularies can match sub-phrases.
    seen = set()
    unique = []
    for item in findings:
        key = (item["section"], item["term"])
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return unique


def _verify_frequencies(note: dict, transcript: str) -> list[dict]:
    """Flag dosing frequencies in the note that contradict the transcript.

    The same 3B run rendered "TDS" as "twice daily" in the Plan prose while the
    medications array correctly said TDS. A frequency that silently halves is
    a dosing error, and it is invisible to any check that only compares drug
    names.
    """
    from vocab import get_vocabulary

    frequencies = {
        key: meta for key, meta in get_vocabulary().abbreviations.items()
        if meta.get("category") == "frequency"
    }

    # Distinct shorthand that prescribes the same thing. SOS and PRN are both
    # "give it if the patient needs it", so a note rendering an SOS order as
    # "as needed" is faithful, not a contradiction. Without this the check
    # fires on correct notes, and a verifier that cries wolf gets ignored
    # precisely when it is right.
    equivalent = [{"SOS", "PRN"}]

    def expand(canonicals: set[str]) -> set[str]:
        out = set(canonicals)
        for group in equivalent:
            if out & group:
                out |= group
        return out

    transcript_norm = normalize_for_match(transcript)
    said = expand({
        meta["canonical"] for key, meta in frequencies.items()
        if f" {key} " in f" {transcript_norm} " or normalize_for_match(meta["expansion"]) in transcript_norm
    })
    if not said:
        return []

    note_text = " ".join(str(note.get(k) or "") for k in SOAP_KEYS)
    note_norm = normalize_for_match(note_text)

    # Keyed by canonical so BD and BID, which share the expansion "twice
    # daily", report once rather than twice.
    conflicts: dict[str, dict] = {}
    for meta in frequencies.values():
        canonical = meta["canonical"]
        expansion = normalize_for_match(meta["expansion"])
        if expansion and expansion in note_norm and canonical not in said:
            conflicts[canonical] = {
                "in_note": meta["expansion"],
                "in_transcript": sorted(said),
            }
    return list(conflicts.values())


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
            "unsupported_findings": [], "frequency_conflicts": [],
            "model": None, "verified": True,
        }

    provider = get_provider()
    system = f"{_SYSTEM_PROMPT}\n\n{_language_clause()}"
    user = f"Dictated transcript (language: {language}):\n\n{transcript}"

    # Greedy decoding is set in config: a clinical note is a transcription
    # task, not a creative one, and sampling here buys variation nobody wants.
    raw = provider.complete(system, user, schema=NOTE_SCHEMA)

    try:
        note = _coerce(_extract_json(raw))
    except (ValueError, json.JSONDecodeError) as exc:
        log.error("unparseable note from %s: %s", provider.name, exc)
        raise NoteBuilderUnavailable(f"model returned unparseable output: {exc}") from exc

    unsupported = _verify(note, transcript)
    findings = _verify_narrative(note, transcript)
    frequencies = _verify_frequencies(note, transcript)

    note["unsupported_medications"] = unsupported
    note["unsupported_findings"] = findings
    note["frequency_conflicts"] = frequencies
    note["verified"] = not (unsupported or findings or frequencies)
    note["model"] = provider.info().get("model")
    note["backend"] = provider.name

    if not note["verified"]:
        log.warning(
            "note failed verification: %d unsupported drugs, %d unsupported findings, %d frequency conflicts",
            len(unsupported), len(findings), len(frequencies),
        )
    return note


def health() -> dict:
    """Whether the note builder can run, without loading any model."""
    return provider_health()
