"""Checks a generated report against the transcript it came from.

The model that structures a report is the same kind of machine `refine.py`
already refuses to trust, doing a job with more room to go wrong. Sorting
sentences into sections is a small step from tidying them, tidying is a small
step from completing them, and a fluent completion in a radiology report is a
finding no-one dictated, written in the department's own house style, sitting
under the heading a doctor skims.

So the report is checked against the transcript rather than reviewed for
plausibility, and every check answers a question with a yes or a no:

  numbers        every number in the report was in the transcript
  measurements   dimensions survive as written -- 3.5 x 3.5 cm, not 3.5 x 5 cm
  laterality     right/left/bilateral were not exchanged
  levels         T3 did not become T4, L4 did not become L5
  anatomy        upper lobe did not become lower lobe
  negation       "no pleural effusion" did not lose its "no"
  provenance     every content sentence traces back to something dictated

Provenance is the strongest and the reason the others can stay simple: it
catches any wording the doctor did not use, including inventions built entirely
from vocabulary the other checks know nothing about. The rest exist because
provenance is fuzzy by necessity -- it has to tolerate the rewording the model
is *asked* to do -- and a number that shifts inside an otherwise faithful
sentence would slip through it.

A failure is not a correction. Nothing here edits the report: it flags the
section, and the flag drives the review window. Silently repairing a model's
mistake would hide the fact that the model made one.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")

# 10 x 8 mm, 2.4 cm, 3.5x3.5 cm -- kept as a unit because the danger is a
# dimension changing while both of its numbers remain somewhere in the text.
_MEASUREMENT = re.compile(
    r"\d+(?:[.,]\d+)?\s*(?:[x×]\s*\d+(?:[.,]\d+)?\s*)*(?:mm|cm|ml|cc|hu)\b", re.I
)

_LATERALITY = {
    "right": r"\bright\b|\brt\.?\b",
    "left": r"\bleft\b|\blt\.?\b",
    "bilateral": r"\bbilateral\b|\bboth\b|\bb/l\b",
}

# C1-C7, T1-T12 (D1-D12 in Indian practice), L1-L5, S1-S5, and disc levels
# written L4-L5 or L4/5.
_LEVEL = re.compile(r"\b([CTDLS])\s*-?\s*(\d{1,2})\b", re.I)

# T1 and T2 are the first two thoracic vertebrae and also the two commonest
# MRI pulse sequences, and every MRI report names the sequences it used.
# "Sequences include T1, T2 and PD fat saturated images" mentions no vertebra
# at all, and reading it as two meant the guard reported that the radiologist
# had dictated T1 and T2 and the report had dropped them -- on every MRI, for
# a finding that was never there. A warning that fires on every report is one
# that gets read past, which costs the warnings that are real.
#
# Only T1 and T2 are ambiguous. T3 upwards, and every C, L and S level, are
# left exactly as they were.
_SEQUENCE_WORDS = re.compile(
    r"\b(sequences?|weighted|fat[\s-]?sat(?:urated)?|PD|STIR|FLAIR|DWI|SWI|GRE|"
    r"TSE|FSE|multi[\s-]?sequence|axial|sagittal|coronal)\b", re.I)

# A range is a range whatever else the sentence says: "disc bulge at T1-T2"
# names two vertebrae even in a sentence that also names the sequences used
# to see them.
_LEVEL_RANGE = re.compile(r"\b[CTDLS]\s*\d{1,2}\s*[-/]\s*[CTDLS]?\s*\d{1,2}\b", re.I)

_AMBIGUOUS = {"T1", "T2"}


def _spans_where(pattern, text: str) -> list[tuple[int, int]]:
    return [m.span() for m in pattern.finditer(text)]


def _sentence_spans_with_sequences(text: str) -> list[tuple[int, int]]:
    """Sentences that are talking about how the scan was taken."""
    return [m.span() for m in re.finditer(r"[^.;]+[.;]?", text)
            if _SEQUENCE_WORDS.search(m.group(0))]


def _inside(span: tuple[int, int], spans: list[tuple[int, int]]) -> bool:
    return any(start <= span[0] and span[1] <= end for start, end in spans)

_ANATOMY_PAIRS = [
    (r"\bupper\s+lobe\b", r"\blower\s+lobe\b"),
    (r"\bupper\s+lobe\b", r"\bmiddle\s+lobe\b"),
    (r"\bmiddle\s+lobe\b", r"\blower\s+lobe\b"),
    (r"\banterior\b", r"\bposterior\b"),
    (r"\bproximal\b", r"\bdistal\b"),
    (r"\bmedial\b", r"\blateral\b"),
    (r"\bsuperior\b", r"\binferior\b"),
]

_NEGATION = re.compile(
    r"\b(?:no|not|without|absent|free\s+of|negative\s+for|denies|ruled\s+out)\b", re.I
)

# Words that sit inside a negation without being the thing negated. "No
# evidence of pleural effusion" negates the effusion, not the evidence, and
# tracking the filler would make every negative statement look like a match for
# every other one.
_NEG_FILLER = {
    "evidence", "obvious", "significant", "appreciable", "definite", "abnormality",
    "abnormalities", "seen", "noted", "present", "identified", "demonstrated",
    "visualised", "visualized", "focal", "gross", "features", "changes", "there",
    "which", "appears", "appear", "shows", "show", "well",
}

_SENTENCE = re.compile(r"[^.;\n]+[.;\n]?")

# A sentence about the dictation rather than about the patient. "Slice
# thickness was not specified" is the model answering the question it was
# asked instead of reporting what was said -- and in a filed report it reads
# as the radiologist having noted the omission, which they did not.
#
# Lives here rather than in report_builder because both need it: that module
# blanks a section made of nothing else, and `check_commentary` below flags
# the one that arrives among real sentences, where deleting it would be an
# edit to a clinical document made behind the doctor's back.
COMMENTARY = re.compile(
    r"(?:radiologist|doctor|dictation|transcript|report)\s+(?:did\s+not|does\s+not|didn't|doesn't)"
    r"|not\s+(?:provided|dictated|mentioned|stated|specified|described|available)"
    r"|no\s+(?:impression|findings?|technique|clinical\s+history|information)\s+"
    r"(?:was|were|is|are)\s+(?:given|provided|dictated|mentioned|stated)"
    r"|^\s*(?:n/?a|none|nil|empty)\s*$",
    re.I,
)


@dataclass
class Finding:
    """One failed check, in words the doctor can act on."""

    check: str
    section: str
    detail: str
    severity: str = "error"        # error blocks; warning flags for review

    def __str__(self) -> str:
        return f"[{self.section}] {self.detail}"


@dataclass
class Result:
    findings: list[Finding] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not any(f.severity == "error" for f in self.findings)

    @property
    def flagged_sections(self) -> set[str]:
        return {f.section for f in self.findings}

    def add(self, check, section, detail, severity="error") -> None:
        self.findings.append(Finding(check, section, detail, severity))

    def as_dict(self) -> dict:
        return {
            "ok": self.ok,
            "findings": [
                {"check": f.check, "section": f.section, "detail": f.detail,
                 "severity": f.severity}
                for f in self.findings
            ],
        }


# "T4, sorry, T3" -- the retracted value, the cue, and the punctuation around
# them. Deliberately narrow: it takes one token before the cue, because a
# radiologist correcting themselves replaces a value, not a sentence.
_SELF_CORRECTION = re.compile(
    r"\b[\w./-]+\s*[,;]?\s*"
    r"(?:sorry|sory|i\s+mean|i\s+meant|correction|rather|apologies|scratch\s+that)"
    r"\s*[,;]?\s+",
    re.I,
)


def strip_self_corrections(text: str) -> str:
    """Drop values the doctor retracted mid-sentence.

    "There is a lesion in T4, sorry, T3" states one level, not two. Every check
    here compares the report against what was dictated, so leaving the retracted
    value in the reference makes the guards punish the correct answer: a report
    that says T3 gets flagged for "missing" T4, and one that wrongly kept T4
    passes. Removing it inverts both -- which is the behaviour the specification
    asks for in its fifth test.

    Resolving the correction in the report text is the model's job. This is only
    about what the checks are entitled to expect.
    """
    return re.sub(r"\s{2,}", " ", _SELF_CORRECTION.sub("", text)).strip()


def _normalise(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", " ", text.lower()).strip()


def _tokens(text: str) -> set[str]:
    return set(_normalise(text).split())


def _numbers(text: str) -> Counter:
    """Free-standing numbers: sizes, counts, durations.

    The digit inside a level or a sequence name is not one of them. It is
    already checked, more precisely, by `check_levels` -- and counting it here
    as well is what turned "T1, T2 and PD" into a complaint that the numbers 1
    and 2 had gone missing from the report.
    """
    tokens = _spans_where(_LEVEL, text)
    return Counter(
        m.group(0).replace(",", ".").rstrip(".")
        for m in _NUMBER.finditer(text)
        if not _inside(m.span(), tokens)
    )


def _measurements(text: str) -> Counter:
    return Counter(re.sub(r"\s+", "", m.group(0).lower()) for m in _MEASUREMENT.finditer(text))


def _levels(text: str) -> Counter:
    # D and T name the same vertebrae; the department uses both, and treating
    # them as different would flag every dorsal spine report.
    sequences = _sentence_spans_with_sequences(text)
    ranges = _spans_where(_LEVEL_RANGE, text)

    counts: Counter = Counter()
    for m in _LEVEL.finditer(text):
        letter = "T" if m.group(1).upper() == "D" else m.group(1).upper()
        token = f"{letter}{int(m.group(2))}"
        if (token in _AMBIGUOUS
                and not _inside(m.span(), ranges)
                and _inside(m.span(), sequences)):
            continue   # a pulse sequence, not a vertebra
        counts[token] += 1
    return counts


def _laterality(text: str) -> Counter:
    counts = Counter()
    for side, pattern in _LATERALITY.items():
        n = len(re.findall(pattern, text, re.I))
        if n:
            counts[side] = n
    return counts


def check_numbers(transcript: str, report: str, section: str, result: Result) -> None:
    """No number may appear in the report that was not dictated.

    Asymmetric on purpose. A number the model dropped is a visible omission the
    doctor will notice reading the draft; a number the model *added* is a
    measurement that was never taken, and it reads exactly like one that was.
    """
    invented = _numbers(report) - _numbers(transcript)
    if invented:
        result.add("numbers", section,
                   f"number(s) not in the dictation: {', '.join(sorted(invented))}")


def check_measurements(transcript: str, report: str, section: str, result: Result) -> None:
    said, wrote = _measurements(transcript), _measurements(report)
    invented = wrote - said
    if invented:
        result.add("measurements", section,
                   f"measurement(s) not dictated: {', '.join(sorted(invented))}")


def check_levels(transcript: str, report: str, section: str, result: Result) -> None:
    """T3 must not become T4. The commonest fluent error in spine reporting."""
    invented = _levels(report) - _levels(transcript)
    if invented:
        result.add("vertebral_levels", section,
                   f"vertebral level(s) not dictated: {', '.join(sorted(invented))}")


def check_laterality(transcript: str, report: str, section: str, result: Result) -> None:
    """Right must not become left.

    Compared as presence rather than count, because the model is expected to
    merge repeated mentions into one sentence. A side appearing in the report
    that was never dictated is the failure; saying "right" once instead of
    three times is not.
    """
    said, wrote = _laterality(transcript), _laterality(report)
    for side in wrote:
        if side not in said:
            # "Bilateral" is a legitimate reading of a dictation that named both
            # sides, so it is only wrong when neither side was mentioned.
            if side == "bilateral" and {"right", "left"} <= set(said):
                continue
            result.add("laterality", section,
                       f'"{side}" appears in the report but was not dictated')


def check_anatomy(transcript: str, report: str, section: str, result: Result) -> None:
    """A confusable anatomical term must not swap for its opposite."""
    for a, b in _ANATOMY_PAIRS:
        for x, y in ((a, b), (b, a)):
            said = re.search(x, transcript, re.I) is not None
            wrote = re.search(y, report, re.I) is not None
            other_said = re.search(y, transcript, re.I) is not None
            if wrote and not other_said and said:
                result.add("anatomy", section,
                           f'report says "{re.sub(chr(92) + "b", "", y)}" '
                           f'but the dictation said "{re.sub(chr(92) + "b", "", x)}"')


def _negated_terms(text: str) -> set[str]:
    """Content words that fall inside a negation's scope.

    Scope runs from the cue to the end of the clause, because that is where a
    radiologist's negation ends: "no pleural effusion or pneumothorax" negates
    both, and "no effusion, but there is consolidation" negates only the first.
    Six words is enough for any of the phrasings in the corpus and short enough
    that the next clause does not leak in.
    """
    terms: set[str] = set()
    for sentence in _SENTENCE.findall(text):
        for cue in _NEGATION.finditer(sentence):
            tail = sentence[cue.end():]
            scope = re.split(r"\b(?:but|however|although|whereas)\b|[,;]", tail)[0]
            words = re.findall(r"[a-z]{4,}", scope.lower())[:6]
            terms.update(w for w in words if w not in _NEG_FILLER)
    return terms


def _asserted_terms(text: str) -> set[str]:
    """Content words in clauses that carry no negation -- positive statements."""
    terms: set[str] = set()
    for sentence in _SENTENCE.findall(text):
        if _NEGATION.search(sentence):
            continue
        terms.update(w for w in re.findall(r"[a-z]{4,}", sentence.lower())
                     if w not in _NEG_FILLER)
    return terms


def check_negation(transcript: str, report: str, section: str, result: Result) -> None:
    """A negative finding must stay negative.

    "No pleural effusion" becoming "a pleural effusion is seen" inverts the
    clinical meaning while changing three words, none of them a number, a side
    or a level -- and every word in the new sentence was in the dictation, so
    provenance sees nothing wrong either. It is the one mutation that defeats
    all the other checks, which is why it gets a check of its own rather than a
    count of negation words.

    The test is directional: something the doctor ruled out must not be
    asserted. A term the doctor negated *and* asserted elsewhere -- an effusion
    absent on one side and present on the other -- is left alone, because the
    report is then entitled to say both.
    """
    negated = _negated_terms(transcript)
    if not negated:
        return
    negated -= _asserted_terms(transcript)
    if not negated:
        return

    for sentence in _SENTENCE.findall(report):
        if len(sentence.strip()) < 12 or _NEGATION.search(sentence):
            continue
        words = {w for w in re.findall(r"[a-z]{4,}", sentence.lower()) if w not in _NEG_FILLER}
        inverted = negated & words
        # Two terms rather than one: a single shared word is usually anatomy
        # that appears in both a negative and a positive statement ("no
        # effusion" and "the lung fields are clear"), while the thing itself
        # being asserted brings its qualifier with it.
        if len(inverted) >= 2:
            result.add("negation", section,
                       f'the dictation ruled this out but the report states it: '
                       f'"{sentence.strip()[:80]}"')


def check_provenance(transcript: str, report: str, section: str, result: Result,
                     threshold: float = 0.55) -> None:
    """Every sentence in the report must be traceable to the dictation.

    The model is asked to reorganise and lightly repair, so this cannot demand
    the verbatim match `note_builder` can. It asks instead that most of a
    sentence's content words were dictated. A wholly invented finding --
    "associated lymphadenopathy is present" against a dictation that never
    mentioned nodes -- has almost no overlap and fails clearly.

    Template boilerplate is exempt: the technique paragraph is the department's
    standard wording for the study, not a claim about this patient, and it is
    supposed to come from the template rather than from the doctor's mouth.
    """
    if section in ("technique",):
        return

    said = _tokens(transcript)
    for raw in _SENTENCE.findall(report):
        sentence = raw.strip()
        if len(sentence) < 25:
            continue
        words = _tokens(sentence)
        if not words:
            continue
        overlap = len(words & said) / len(words)
        if overlap < threshold:
            result.add("provenance", section,
                       f'not traceable to the dictation: "{sentence[:90]}"'
                       + ("..." if len(sentence) > 90 else ""))


def check_omissions(transcript: str, report: str, section: str, result: Result) -> None:
    """Things the doctor dictated that no part of the report mentions.

    Run once against the whole report rather than per section, and that is the
    entire point of it being separate. A side, a level or a measurement belongs
    wherever the model put it: an impression that summarises "features of an
    active infective process" without repeating "right upper lobe" is a
    correctly written impression, and checking each section against the whole
    dictation flags every one of them.

    Omissions are warnings. A dropped finding is visible to a doctor reading
    the draft in a way an added one is not, so it is worth mentioning and not
    worth blocking on.
    """
    missing_numbers = _numbers(transcript) - _numbers(report)
    if missing_numbers:
        result.add("numbers", section,
                   f"dictated number(s) missing from the report: "
                   f"{', '.join(sorted(missing_numbers))}", severity="warning")

    missing_levels = _levels(transcript) - _levels(report)
    if missing_levels:
        result.add("vertebral_levels", section,
                   f"dictated vertebral level(s) missing from the report: "
                   f"{', '.join(sorted(missing_levels))}", severity="warning")

    said, wrote = _laterality(transcript), _laterality(report)
    for side in said:
        if side in wrote:
            continue
        # Naming both sides and writing "bilateral" is the same statement.
        if side in ("right", "left") and "bilateral" in wrote:
            continue
        if side == "bilateral" and {"right", "left"} <= set(wrote):
            continue
        result.add("laterality", section,
                   f'dictated "{side}" does not appear anywhere in the report',
                   severity="warning")


# Words that name the study rather than describe the patient. A radiologist
# opens with "X-ray chest PA view" or "MRI brain plain", and that sentence is
# absorbed into the report's format and heading rather than appearing under
# Findings -- so demanding it appear would flag the opening line of half the
# dictations in the department.
_STUDY_WORDS = {
    "xray", "ray", "scan", "study", "view", "views", "film", "films", "image",
    "images", "plain", "contrast", "post", "pre", "axial", "sagittal", "coronal",
    "sequence", "sequences", "protocol", "series", "performed", "done", "taken",
    "lateral", "oblique", "erect", "supine", "prone", "screening", "routine",
    "brain", "chest", "abdomen", "pelvis", "spine", "neck", "thorax", "head",
    "knee", "shoulder", "wrist", "ankle", "hip", "elbow", "breast", "thyroid",
    "cervical", "lumbar", "dorsal", "lumbosacral", "whole", "both", "bilateral",
    "computed", "tomography", "magnetic", "resonance", "ultrasound", "sonography",
    "radiograph", "mammography", "angiography", "doppler", "hrct", "cect", "nect",
    "ncct", "usg", "mri", "with", "without", "left", "right",
}


def _is_a_finding(sentence: str) -> bool:
    """Whether a dictated sentence says something about the patient.

    Counted in content words rather than characters. A 20-character floor
    skipped "No pleural effusion" -- nineteen characters, a complete clinical
    statement, and exactly the kind of negative finding whose absence changes
    what the report says.

    A sentence made only of study words is naming the examination, not
    reporting on it, and is not expected to reappear in the findings.
    """
    words = re.findall(r"[a-z]{4,}", sentence.lower())
    if len(words) < 2:
        return False
    return len([w for w in words if w not in _STUDY_WORDS]) >= 2


def check_coverage(transcript: str, report: str, section: str, result: Result) -> None:
    """Every clinical sentence dictated must appear somewhere in the report.

    The mirror of provenance, and needed for the opposite failure. Provenance
    asks whether what was written was said; this asks whether what was said was
    written. A model that drops a finding passes provenance perfectly -- every
    sentence it kept is faithful -- and the report is still missing a lesion.

    Observed on a three-finding dictation into the authored CT format: the
    model returned one finding and dropped a cavitary lesion and mediastinal
    lymphadenopathy. Nothing else in this file noticed, because neither dropped
    sentence carried a number or a side.

    A sentence counts as covered when most of its content words appear in the
    report. That tolerates the rewording the model is asked to do, and still
    catches a sentence that is simply gone.
    """
    # Counted in content words rather than characters. A 20-character floor
    # skipped "No pleural effusion" -- nineteen characters, a complete clinical
    # statement, and precisely the kind of negative finding whose absence
    # changes what the report says. Two content words is the shortest thing
    # worth checking; one is a fragment.
    said = [s.strip() for s in _SENTENCE.findall(transcript)
            if _is_a_finding(s)]
    if not said:
        return

    wrote = {w for w in re.findall(r"[a-z]{4,}", report.lower())}
    for sentence in said:
        words = {w for w in re.findall(r"[a-z]{4,}", sentence.lower())}
        if not words:
            continue
        if len(words & wrote) / len(words) < 0.5:
            result.add("coverage", section,
                       f'you dictated this but it does not appear in the report: '
                       f'"{sentence[:90]}"' + ("..." if len(sentence) > 90 else ""))


# Run against each section, because each is a claim in its own right and an
# invention in one is an invention regardless of what the others say.
def check_commentary(transcript: str, report: str, section: str, result: Result) -> None:
    """Flag commentary about the dictation that the radiologist did not dictate.

    Not deleted. `report_builder._drop_meta_commentary` blanks a section that
    is nothing but commentary, deliberately and only then: removing a sentence
    from a section that also carries real content is an edit to a clinical
    document, and this codebase does not make those without being asked. So
    the sentence stays and the doctor is told it is there.

    A phrase the radiologist actually said is left alone. "The patient could
    not be positioned prone" is a fact about the examination, and it matches
    the same pattern.
    """
    said = transcript.lower()
    for sentence in (line.strip() for line in _SENTENCE.findall(report or "")):
        if not sentence or not COMMENTARY.search(sentence):
            continue
        if sentence.lower().rstrip(".;") in said:
            continue
        result.add("commentary", section,
                   f"this describes the dictation rather than the patient, and was not "
                   f"dictated: {sentence.strip()!r}", severity="warning")


SECTION_CHECKS = (
    check_numbers,
    check_measurements,
    check_levels,
    check_laterality,
    check_anatomy,
    check_negation,
    check_provenance,
    check_commentary,
)

# Run once against the assembled report, because asking whether something was
# dropped only has an answer at the level of the whole document.
REPORT_CHECKS = (check_omissions, check_coverage)


def validate(transcript: str, sections: dict[str, str]) -> Result:
    """Check a generated report against the dictation it came from."""
    result = Result()
    # Every check below measures the report against this, so the retraction is
    # removed once, here, rather than in seven places that could disagree.
    transcript = strip_self_corrections(transcript)
    for section, text in sections.items():
        if not text or not text.strip():
            continue
        for check in SECTION_CHECKS:
            check(transcript, text, section, result)

    whole = "\n".join(t for t in sections.values() if t and t.strip())
    if whole:
        for check in REPORT_CHECKS:
            check(transcript, whole, "report", result)

    if result.findings:
        log.info("validation: %d finding(s) across %s",
                 len(result.findings), ", ".join(sorted(result.flagged_sections)))
    return result
