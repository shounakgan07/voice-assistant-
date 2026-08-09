"""Sorts a corrected transcript into SOAP sections.

The model is a sorter, not a writer. It decides which section each sentence
belongs in and copies it across unchanged; it does not reword, summarise or
compose. A clinical record should say what the clinician said, and any
paraphrase is a small unreviewed edit to a medical document.

That constraint also removes most of the room for the dangerous failure. A
model asked to *write* a note will not say "the transcript does not mention
vitals" — it will write plausible vitals, because plausible text is what it is
trained to produce. A model asked only to *sort* has nowhere to put an
invention.

Four things enforce it:

  1. The prompt permits copying only, and gives the model an explicit place to
     put gaps (`not_captured`) so omitting is an available action.
  2. Output is JSON against a fixed schema — on llama.cpp this compiles to a
     grammar, so a malformed note is unreachable rather than merely unlikely.
  3. Every medication is checked back against the transcript.
  4. Every sentence in every section is checked to be present in the
     transcript, on normalised text so punctuation and casing do not count as
     changes.

Guard 4 is the strongest and supersedes the vocabulary-based check: that one
only notices fabrication using terms it knows, while this notices any wording
the doctor did not use. The prompt shapes behaviour; only the guards detect
when shaping failed.

Note that verbatim copying and translation are mutually exclusive — a
translated sentence is not the one the doctor said — so the note is in whatever
language was dictated, and NOTE_LANGUAGE no longer applies.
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

_SYSTEM_PROMPT = """You are a clinical scribe. You sort a doctor's dictated sentences into SOAP sections. You are a sorter, not a writer.

ABSOLUTE RULE: COPY the doctor's sentences EXACTLY as they appear in the transcript. Reproduce them word for word, character for character. You decide only which section each sentence belongs in.

You must NOT:
- reword, rephrase, or "improve" anything
- summarise, shorten, or condense
- expand abbreviations or correct grammar
- merge sentences or split them
- add any word the doctor did not say
- invent vital signs, findings, diagnoses, or advice

Every sentence you output must be findable, verbatim, in the transcript. If you cannot copy a sentence exactly, leave it out.

If a SOAP section has nothing in the transcript, return an empty string for it. Empty is correct. Never fill a section to make the note look complete.

The medications array is the one exception: there you extract the drug, strength and frequency into separate fields, still using the doctor's own words for each value.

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

# Verbatim copying and translation are mutually exclusive: a translated sentence
# is by definition not the one the doctor said. Copying wins, so NOTE_LANGUAGE
# no longer controls the note's language — the dictation does. A Hindi
# dictation produces a Hindi note.
_LANGUAGE_CLAUSE = (
    "Keep every sentence in the language the doctor used. Do NOT translate. "
    "A Hindi or Marathi sentence stays in Hindi or Marathi, exactly as transcribed. "
    "Drug names are already in Latin script in the transcript; leave them as they are."
)


# Kept as the name main.py catches; the provider layer raises the same class.
NoteBuilderUnavailable = LLMUnavailable


def _language_clause() -> str:
    return _LANGUAGE_CLAUSE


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


def _verify_extractive(note: dict, transcript: str) -> list[dict]:
    """Flag sentences in the note that are not copied from the transcript.

    The strongest guard available, and it supersedes rather than replaces the
    vocabulary-based check below. That one can only notice fabrication that
    happens to use a term it knows about; this one notices *any* wording the
    doctor did not use, because the note is supposed to be a rearrangement of
    the transcript and nothing else.

    Comparison is on normalised text, so punctuation and casing differences do
    not register as fabrication — the model reformatting "chest is clear." to
    "Chest is clear" is not a content change. Anything that survives that is a
    genuine difference in words.
    """
    haystack_words = normalize_for_match(transcript).split()
    if not haystack_words:
        return []

    invented = []
    for section in SOAP_KEYS:
        text = (note.get(section) or "").strip()
        if not text:
            continue

        for sentence in re.split(r"(?<=[.;])\s+|\n+", text):
            sentence = sentence.strip(" .;,\n")
            words = normalize_for_match(sentence).split()
            # Fragments are skipped: a two-word clause matches too easily to
            # mean anything, and flagging it would be noise.
            if len(words) < 3:
                continue
            if not _is_subsequence(words, haystack_words):
                invented.append({"section": section, "text": sentence})
    return invented


def _is_subsequence(needle: list[str], haystack: list[str]) -> bool:
    """Whether every word appears in the transcript, in order.

    Sub-selection is allowed, addition is not — which is exactly the line
    between sorting and rewriting. A compound sentence often has to be split
    across sections ("On examination temperature is 101.2, throat is congested"
    puts the vital in one place and the finding in another), so requiring a
    contiguous match flags correct behaviour. But any word the doctor did not
    say, or said in a different order, breaks the subsequence and is caught.

    Omission is deliberately not treated as fabrication here. Dropping content
    is a real risk — a vital sign left out of a note matters — but it is a
    different failure from inventing content, and this guard is about the
    latter. The verbatim transcript above the note remains the record.
    """
    iterator = iter(haystack)
    return all(word in iterator for word in needle)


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
            "unsupported_findings": [], "frequency_conflicts": [], "rewritten_sentences": [],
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
    rewritten = _verify_extractive(note, transcript)

    note["unsupported_medications"] = unsupported
    note["unsupported_findings"] = findings
    note["frequency_conflicts"] = frequencies
    note["rewritten_sentences"] = rewritten
    note["verified"] = not (unsupported or findings or frequencies or rewritten)
    note["model"] = provider.info().get("model")
    note["backend"] = provider.name

    if not note["verified"]:
        log.warning(
            "note failed verification: %d unsupported drugs, %d unsupported findings, "
            "%d frequency conflicts, %d rewritten sentences",
            len(unsupported), len(findings), len(frequencies), len(rewritten),
        )
    return note


def health() -> dict:
    """Whether the note builder can run, without loading any model."""
    return provider_health()
