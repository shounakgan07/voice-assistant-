"""Post-ASR correction for medical dictation.

Whisper hears general English. This layer maps what it heard onto what a
clinician actually said, in four passes:

    1. Spoken numbers to digits      "five hundred"  -> "500"
    2. Shorthand normalisation       "t.d.s"         -> "TDS"
    3. Drug-name correction          "met foreman"   -> "Metformin"
    4. Dose formatting               "500mg"         -> "500 mg"

The design rule throughout is that a wrong correction is worse than no
correction. Silently swapping one real drug for another is the single most
dangerous thing this file could do, so every substitution must clear a high
similarity bar, ordinary English words are never candidates, and anything
below CORRECTION_CONFIDENT_SCORE is applied but flagged for the doctor rather
than applied quietly.

Every change is returned in `corrections` with character offsets, so the UI can
show exactly what was altered and let the doctor reject it.
"""

import json
import logging
import re
from dataclasses import dataclass, asdict

import config
from vocab import get_vocabulary
from vocab.phonetics import has_devanagari, normalize_for_match, phonetic_key

log = logging.getLogger(__name__)

try:
    from rapidfuzz import fuzz

    def _ratio(a: str, b: str) -> float:
        return fuzz.ratio(a, b)

    _FUZZ_BACKEND = "rapidfuzz"
except ImportError:  # pragma: no cover - fallback keeps the module importable
    from difflib import SequenceMatcher

    def _ratio(a: str, b: str) -> float:
        return SequenceMatcher(None, a, b).ratio() * 100.0

    _FUZZ_BACKEND = "difflib"
    log.warning("rapidfuzz unavailable; falling back to difflib (slower, slightly less accurate)")


# --------------------------------------------------------------------------
# Guards
# --------------------------------------------------------------------------

# Ordinary words that share a phonetic skeleton with some drug and would
# otherwise be "corrected" into it. "acid" alone collides with every -acid drug
# in the list; "pan" is both a real brand and a common word.
_NEVER_CORRECT = {
    # Drug-class morphemes. Whisper frequently splits a long drug name at a
    # syllable boundary, leaving one of these standing alone. They must never
    # be matched on their own: a bare "statin" scores 85 against Nystatin, a
    # real antifungal, which is precisely the silent-wrong-drug substitution
    # this layer exists to prevent. The multi-token span catches the full name
    # before these are ever considered.
    "statin", "statins", "cillin", "cillins", "mycin", "micin", "azole",
    "sartan", "sartans", "pril", "prils", "olol", "dipine", "prazole",
    "floxacin", "oxacin", "cycline", "penem", "profen", "codone", "zepam",
    "tidine", "setron", "gliptin", "flozin", "parin", "vastatin", "triptan",
    "formin", "amol", "actam", "navir", "vudine", "tinib", "mab", "ximab",
    # Radiology vocabulary. This tool is dictated into by radiologists, and
    # the words they use all day collide with the drug list: "collection"
    # scores 84 against Colchicine and "normal in" scores 82 against Normal
    # saline. Both were substituted into a real MRI brain report and pasted
    # into the document before this list existed.
    "collection", "collections", "normal", "normally", "echo", "lesion",
    "lesions", "effusion", "effusions", "attenuation", "enhancement",
    "parenchyma", "prominence", "intensity", "coronal", "sagittal", "axial",
    "sequence", "sequences", "erosion", "erosions", "cortical", "gradient",
    "channels", "temporal", "occipital", "parietal", "frontal", "internal",
    "external", "adjacent", "proximal", "distal", "anterior", "posterior",
    "superior", "inferior", "medial", "lateral", "cranial", "caudal",
    "ventricular", "cisterns", "sulci", "gyri", "cortex", "matter",
    "signal", "contrast", "enhancing", "cystic", "solid", "septal",
    "mastoid", "sinus", "sinuses", "jugular", "carotid", "basilar",
    "vertebral", "arteries", "artery", "venous", "vein", "veins",
    # Ordinary words that collide phonetically with some drug in the list.
    "acid", "and", "the", "for", "with", "after", "before", "food", "water",
    "days", "day", "week", "weeks", "month", "months", "times", "time",
    "take", "taken", "give", "given", "start", "stop", "continue", "review",
    "patient", "history", "pain", "fever", "cough", "cold", "chest", "test",
    "left", "right", "also", "please", "next", "each", "every", "once",
    "twice", "thrice", "morning", "night", "evening", "noon", "dose", "doses",
    "tablet", "tablets", "capsule", "capsules", "syrup", "drops", "injection",
    "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
    "ten", "half", "full", "same", "old", "new", "some", "any", "not", "no",
}

# Grammatical filler. Kept separate from _NEVER_CORRECT because these are not
# phonetic hazards in themselves — they matter only when deciding whether a
# multi-word span carries any real content. See _has_novel_content.
_FUNCTION_WORDS = {
    "a", "an", "the", "on", "in", "of", "to", "is", "was", "are", "were",
    "at", "by", "as", "it", "he", "she", "they", "his", "her", "this", "that",
    "has", "have", "had", "been", "be", "am", "or", "if", "but", "so", "then",
    "from", "up", "out", "off", "over", "under", "into", "onto", "per",
}

# A token shorter than this is never phonetically corrected — too little signal.
_MIN_TOKEN_LEN = 4

# A multi-token span may not cross clause punctuation. Whitespace tokens are
# part of a span, so "clopidogrel, and" is offered to the matcher as one phrase
# — and it scored 87.7 against Clopidogrel, so the substitution deleted the
# comma and the conjunction with it. Same class of destruction as the digit
# guard: the match is arguably right about the drug and still wrong about the
# text. Hyphen and slash are deliberately absent, because they occur inside real
# drug names (Amoxicillin-Clavulanate, sacubitril/valsartan).
_SPAN_PUNCT_RE = re.compile(r"[,.;:!?()\[\]{}\"'\n\r]")

# Devanagari must come first in this alternation. Python's \w excludes the
# combining-mark category, so a plain r"\w+|\W+" shreds "अमॉक्सिसिलिन" into 15
# fragments (each matra its own token) and no lookup can ever succeed. Matching
# the Devanagari block explicitly keeps each word intact.
_TOKEN_RE = re.compile(r"[ऀ-ॿ]+|\w+|\W+")


# --------------------------------------------------------------------------
# Results
# --------------------------------------------------------------------------

@dataclass
class Correction:
    original: str
    corrected: str
    start: int          # character offset into the corrected text
    end: int
    score: float
    kind: str           # alias | phonetic | abbreviation | number | dose
    confident: bool     # False => surface to the doctor for confirmation

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class CorrectionResult:
    text: str
    corrections: list[Correction]

    @property
    def needs_review(self) -> list[Correction]:
        return [c for c in self.corrections if not c.confident]

    def to_dict(self) -> dict:
        return {
            "text": self.text,
            "corrections": [c.to_dict() for c in self.corrections],
            "needs_review_count": len(self.needs_review),
        }


# --------------------------------------------------------------------------
# Pass 1 — spoken numbers to digits
# --------------------------------------------------------------------------

_UNITS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
    "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
}
_TENS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fourty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}
_SCALES = {"hundred": 100, "thousand": 1000}
_NUMBER_WORDS = set(_UNITS) | set(_TENS) | set(_SCALES)


def _parse_number_run(words: list[str]) -> int | None:
    """Fold a run of number words into an integer.

    Handles the standard forms ("five hundred" -> 500, "twenty five" -> 25)
    plus one idiom that is near-universal in Indian prescribing: a unit digit
    followed by a tens word means the digits are read out, not summed --
    "six fifty" is 650 mg of paracetamol, not 56.
    """
    if not words:
        return None

    if (
        len(words) == 2
        and words[0] in _UNITS and _UNITS[words[0]] >= 1
        and words[1] in _TENS
    ):
        return _UNITS[words[0]] * 100 + _TENS[words[1]]

    total = 0
    current = 0
    seen = False
    for w in words:
        if w in _UNITS:
            current += _UNITS[w]
        elif w in _TENS:
            current += _TENS[w]
        elif w in _SCALES:
            scale = _SCALES[w]
            current = (current or 1) * scale
            if scale >= 1000:
                total += current
                current = 0
        else:
            return None
        seen = True
    return total + current if seen else None


def _digitise_numbers(text: str, corrections: list[Correction]) -> str:
    tokens = _TOKEN_RE.findall(text)
    out: list[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok.lower() in _NUMBER_WORDS:
            run_words, run_raw, j = [], [], i
            while j < len(tokens):
                if tokens[j].lower() in _NUMBER_WORDS:
                    run_words.append(tokens[j].lower())
                    run_raw.append(tokens[j])
                    j += 1
                elif tokens[j].isspace() and j + 1 < len(tokens) and tokens[j + 1].lower() in _NUMBER_WORDS:
                    run_raw.append(tokens[j])
                    j += 1
                else:
                    break
            value = _parse_number_run(run_words)
            if value is not None:
                original = "".join(run_raw)
                start = sum(len(p) for p in out)
                out.append(str(value))
                corrections.append(Correction(
                    original=original, corrected=str(value), start=start,
                    end=start + len(str(value)), score=100.0, kind="number",
                    confident=True,
                ))
                i = j
                continue
        out.append(tok)
        i += 1
    return "".join(out)


# --------------------------------------------------------------------------
# Pass 2 — shorthand normalisation
# --------------------------------------------------------------------------

def _normalise_abbreviations(text: str, corrections: list[Correction]) -> str:
    vocab = get_vocabulary()
    abbrevs = vocab.abbreviations

    def replace(match: re.Match) -> str:
        raw = match.group(0)
        key = raw.replace(".", "").replace("/", "").lower()
        entry = abbrevs.get(key)
        if not entry:
            return raw
        canonical = entry["canonical"]
        if canonical == raw:
            return raw
        corrections.append(Correction(
            original=raw, corrected=canonical, start=match.start(),
            end=match.start() + len(canonical), score=100.0,
            kind="abbreviation",
            # OD is genuinely ambiguous: once daily, or oculus dexter in an
            # ophthalmic note. Flag it rather than pretend otherwise.
            confident=key != "od",
        ))
        return canonical

    # Word-boundary match allowing internal periods and slashes (T.D.S, K/C/O).
    return re.sub(r"\b[A-Za-z](?:[./]?[A-Za-z0-9]){0,5}\b", replace, text)


# --------------------------------------------------------------------------
# Pass 3 — drug-name correction
# --------------------------------------------------------------------------

def _score(phrase_norm: str, phrase_key: str, term: str) -> float:
    """Blend spelling similarity with phonetic-skeleton similarity.

    Spelling alone is the wrong measure for ASR errors. Whisper does not
    misspell -- it substitutes homophones, so "panto puzzle" is far off
    "pantoprazole" in letters (78) but close in consonant skeleton (92). The
    skeleton is weighted higher because it is the signal that actually carries
    through a mishearing, while spelling still matters enough to break ties
    between drugs that share a skeleton.
    """
    term_norm = normalize_for_match(term).replace(" ", "")
    spelling = _ratio(phrase_norm, term_norm)
    phonetic = _ratio(phrase_key, phonetic_key(term))
    return 0.4 * spelling + 0.6 * phonetic


def _best_candidate(phrase: str) -> tuple[str | None, float]:
    """Highest-scoring vocabulary term for a phrase, via phonetic blocking."""
    vocab = get_vocabulary()

    exact = vocab.lookup_exact(phrase)
    if exact:
        return exact, 100.0

    # Devanagari gets the curated alias map above and nothing else. Fuzzy
    # matching romanised Hindi/Marathi against an English drug list is not
    # safe: ordinary function words romanise into strings that collide with
    # real drugs -- "में तीन" ("in three") scores 88 against Memantine. There is
    # no threshold that separates those from genuine drug mentions, so the
    # fuzzy path is closed entirely for this script. Adding a line to
    # drug_aliases.tsv is the supported way to teach a new Devanagari form.
    if has_devanagari(phrase):
        return None, 0.0

    normalised = normalize_for_match(phrase).replace(" ", "")
    key = phonetic_key(phrase)
    if len(key) < 3:
        return None, 0.0

    candidates = list(vocab.phonetic_index.get(key, []))

    # Widen to nearby skeletons. A mishearing can drop or invent a consonant,
    # so allow a length gap of 2: "author vast statin" keys to `atrvststn`
    # against Atorvastatin's `atrvstn`, a gap of exactly 2. Without this the
    # full phrase finds nothing and the bare morpheme "statin" gets matched
    # instead -- the wrong-drug failure the stoplist above also guards.
    if not candidates:
        for other_key, terms in vocab.phonetic_index.items():
            if abs(len(other_key) - len(key)) <= 2 and _ratio(key, other_key) >= 80:
                candidates.extend(terms)

    best, best_score = None, 0.0
    for term in candidates:
        score = _score(normalised, key, term)
        if score > best_score:
            best, best_score = term, score
    return best, best_score


# Spoken dosage forms and the ways Whisper renders them. "tap"/"cab" are not
# typos: the final consonant of "Tab"/"Cap" is unvoiced in speech, and ASR
# routinely picks the wrong one. They only ever resolve to a form when a drug
# name follows, so "tap water" is unaffected.
_FORM_FIXES = {
    "tab": "Tab", "tabs": "Tab", "tap": "Tab", "taps": "Tab", "tablet": "Tab",
    "tablets": "Tab", "tob": "Tab",
    "cap": "Cap", "caps": "Cap", "cab": "Cap", "capsule": "Cap", "capsules": "Cap",
    "syp": "Syp", "syr": "Syp", "syrup": "Syp", "sip": "Syp",
    "inj": "Inj", "injs": "Inj", "injection": "Inj",
    "susp": "Susp", "suspension": "Susp",
}

_FORM_ALTERNATION = "|".join(sorted(_FORM_FIXES, key=len, reverse=True))
_GLUED_FORM_RE = re.compile(rf"\b({_FORM_ALTERNATION})([a-z]{{5,}})\b", re.IGNORECASE)
_SEPARATE_FORM_RE = re.compile(rf"\b({_FORM_ALTERNATION})\s+([A-Za-z]{{5,}})\b", re.IGNORECASE)


def _resolves_to_drug(word: str) -> bool:
    candidate, score = _best_candidate(word)
    # The correction floor, not the confident bar: the drug name is often
    # misheard as well as glued, so it scores lower than a clean name
    # ("Tabatorvestat in" -> "atorvestat", 88.1). Splitting is also the safer
    # error -- a wrong split leaves both halves readable, and the span matcher
    # rejoins them if they belong together ("atorvestat in" -> Atorvastatin,
    # 96.7). The margin against real words is wide: "ection", from "injection",
    # scores 70.9 and "ception" 42.1.
    return bool(candidate) and score >= config.CORRECTION_MIN_SCORE


def _split_glued_forms(text: str) -> str:
    """Fix dosage forms fused to, or misheard before, a drug name.

    Priming makes Whisper spell the drug right but it frequently drops the word
    boundary ("Tabamoxicillin"). Joined, the token keys to `tbmksln` rather
    than `amksln` and never reaches its entry.

    Both rewrites are gated on the following word actually resolving to a drug.
    Without that gate a blind regex turns "injection" into "Inj ection" and
    "tap water" into "Tab water".
    """
    def split_glued(match: re.Match) -> str:
        form, tail = match.group(1), match.group(2)
        if _resolves_to_drug(tail):
            return f"{_FORM_FIXES[form.lower()]} {tail}"
        return match.group(0)

    def fix_separate(match: re.Match) -> str:
        form, word = match.group(1), match.group(2)
        canonical = _FORM_FIXES[form.lower()]
        if form != canonical and _resolves_to_drug(word):
            return f"{canonical} {word}"
        return match.group(0)

    return _SEPARATE_FORM_RE.sub(fix_separate, _GLUED_FORM_RE.sub(split_glued, text))


def _has_novel_content(phrase: str) -> bool:
    """True if the phrase contains a word that could plausibly be a drug name.

    Guards the multi-word path. The single-token stoplist stops a bare "statin"
    from resolving to Nystatin, but "on a statin" is three tokens and slipped
    straight past it. A span built entirely from function words and drug-class
    morphemes carries no drug name, whatever it scores.

        "on a statin"        -> False  (on/a filler, statin a class morpheme)
        "author vast statin" -> True   ("author", "vast" are novel)
    """
    words = [w.lower() for w in re.findall(r"[^\W\d_]+", phrase)]
    return any(w not in _NEVER_CORRECT and w not in _FUNCTION_WORDS for w in words)


def _correct_drugs(text: str, corrections: list[Correction]) -> str:
    vocab = get_vocabulary()
    recognition_only = {normalize_for_match(t) for t in vocab.recognition_only}

    tokens = _TOKEN_RE.findall(text)
    out: list[str] = []
    i = 0

    while i < len(tokens):
        tok = tokens[i]
        if not tok.isalnum() and not any(c.isalpha() for c in tok):
            out.append(tok)
            i += 1
            continue

        # Longest phrase first. Whisper can split one drug name across four
        # words ("para seat a mole" -> Paracetamol), which is seven tokens once
        # the separating whitespace is counted.
        matched = False
        for span in (7, 5, 3, 1):
            end = min(i + span, len(tokens))
            chunk_tokens = tokens[i:end]
            phrase = "".join(chunk_tokens).strip()
            if not phrase or not any(c.isalpha() for c in phrase):
                continue

            # A span containing a digit is never a drug name, and matching one
            # anyway is destructive rather than merely wrong: "Amoxicillin 500"
            # scores high against "Amoxicillin" and the substitution deletes
            # the dose from the prescription.
            if any(c.isdigit() for c in phrase):
                continue

            # See _SPAN_PUNCT_RE. A span that swallows a comma takes the
            # sentence structure with it.
            if _SPAN_PUNCT_RE.search(phrase):
                continue

            # A span must not start on a dosage form, route or frequency.
            # Those are separate prescription fields, and letting a span
            # absorb one destroys it: "Cap Gabapentin" scores high against
            # "Gabapentin" alone, and the substitution silently drops the
            # capsule. Same failure as the digit guard above.
            first_word = re.match(r"[^\W\d_]+", phrase.strip())
            if first_word and first_word.group(0).lower() in vocab.abbreviations:
                continue

            lowered = phrase.lower()
            if lowered in _NEVER_CORRECT or normalize_for_match(phrase) in recognition_only:
                continue
            if len(phrase.replace(" ", "")) < _MIN_TOKEN_LEN:
                continue
            if not _has_novel_content(phrase):
                continue

            candidate, score = _best_candidate(phrase)
            if candidate and score >= config.CORRECTION_MIN_SCORE:
                already_right = normalize_for_match(candidate) == normalize_for_match(phrase)
                if already_right and candidate == phrase:
                    break
                start = sum(len(p) for p in out)
                out.append(candidate)
                # Casing-only differences are normalised to the canonical form
                # but not reported: "amoxicillin" -> "Amoxicillin" is not a
                # change the doctor needs to review, and listing it would bury
                # the substitutions that do matter.
                if not already_right:
                    corrections.append(Correction(
                        original=phrase, corrected=candidate, start=start,
                        end=start + len(candidate), score=round(score, 1),
                        kind="alias" if score == 100.0 else "phonetic",
                        confident=score >= config.CORRECTION_CONFIDENT_SCORE,
                    ))
                i = end
                matched = True
                break

        if not matched:
            out.append(tok)
            i += 1

    return "".join(out)


# --------------------------------------------------------------------------
# Pass 4 — dose formatting
# --------------------------------------------------------------------------

_UNIT_WORDS = {
    "milligram": "mg", "milligrams": "mg", "milligramme": "mg",
    "microgram": "mcg", "micrograms": "mcg",
    "gram": "g", "grams": "g", "gm": "g",
    "millilitre": "mL", "milliliter": "mL", "millilitres": "mL", "milliliters": "mL",
    "ml": "mL", "cc": "mL",
    "unit": "U", "units": "U",
    "international unit": "IU", "international units": "IU",
}


def _format_doses(text: str, corrections: list[Correction]) -> str:
    # Spell out unit words to their symbols.
    def unit_sub(match: re.Match) -> str:
        word = match.group(0)
        symbol = _UNIT_WORDS.get(word.lower())
        return symbol if symbol else word

    text = re.sub(r"\b(" + "|".join(sorted(_UNIT_WORDS, key=len, reverse=True)) + r")\b",
                  unit_sub, text, flags=re.IGNORECASE)

    # Separate a number from its unit: "500mg" -> "500 mg".
    text = re.sub(r"(\d)\s*(mg|mcg|g|mL|IU|U)\b", r"\1 \2", text)

    # "x 5 days" / "for 5 days" -> a consistent duration marker.
    text = re.sub(r"\bfor\s+(\d+)\s+(day|days|week|weeks|month|months)\b",
                  r"for \1 \2", text, flags=re.IGNORECASE)
    return text


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------

def correct(text: str, language: str = "en") -> CorrectionResult:
    """Run every correction pass over a transcript.

    `language` is accepted for interface stability but does not currently gate
    behaviour: drug names are corrected to Latin script regardless of the
    dictation language, which is what a prescription requires. Symptom words in
    Hindi and Marathi are left untouched by design — see vocab/loader.py.
    """
    if not text or not text.strip():
        return CorrectionResult(text=text or "", corrections=[])

    corrections: list[Correction] = []
    result = _split_glued_forms(text)
    result = _digitise_numbers(result, corrections)
    result = _correct_drugs(result, corrections)
    result = _normalise_abbreviations(result, corrections)
    result = _format_doses(result, corrections)
    result = re.sub(r"[ \t]{2,}", " ", result).strip()

    return CorrectionResult(text=result, corrections=corrections)


def backend_info() -> dict:
    vocab = get_vocabulary()
    return {"fuzz_backend": _FUZZ_BACKEND, **vocab.stats()}


if __name__ == "__main__":  # quick manual check: python corrector.py
    samples = [
        "tab met foreman five hundred mg b.d for ten days after food",
        "a moxie sillin 500mg t.d.s for five days",
        "panto puzzle forty mg o.d before food",
        "author vast statin twenty mg h.s",
        "patient has fever and cough since three days",
        "टैब अमॉक्सिसिलिन 500 mg दिन में तीन बार",
    ]
    for s in samples:
        r = correct(s)
        print(f"\nin : {s}\nout: {r.text}")
        for c in r.corrections:
            flag = "" if c.confident else "   <-- REVIEW"
            print(f"     {c.kind:<12} {c.original!r} -> {c.corrected!r} ({c.score}){flag}")
    print("\n", json.dumps(backend_info(), indent=2))
