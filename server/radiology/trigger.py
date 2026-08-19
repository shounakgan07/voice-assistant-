"""The spoken instruction that asks for a report, and nothing else.

A radiologist says what they see. Somewhere in that they may also say which
report format they want it in -- "refer the CT format", "use the MR format" --
and that phrase is an instruction to this tool rather than a finding about the
patient. Two things follow, and both matter.

**No trigger means no report.** The dictation is inserted as spoken, exactly as
the tool behaved before any of this existed. Guessing the examination from the
words is possible -- `context.py` can do it -- but a guess turns every mention
of a scan into a filed report, and a doctor who wanted to type a sentence gets
a template instead. Asked-for beats inferred.

**The instruction is removed before the report is built.** If "refer the CT
format" stayed in the transcript it would be sorted into a section and read
back as though the doctor had said it about the patient. Everything downstream
sees the dictation with the instruction cut out.

Recognition is deliberately narrow. It requires the word *format*, *template*
or *report* with a modality beside it, so "the previous CT showed a nodule"
does not silently file the note as a CT report. And the two-letter codes are
matched case-sensitively, because `MG` is a modality and `mg` is a dose --
matching those loosely would turn "Metformin 500 mg" into a mammography
report.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

# The PACS modality codes, and the words a doctor says instead of them.
# Case-sensitive entries are the bare codes; the spelled-out forms are matched
# case-insensitively because nobody capitalises "ultrasound".
MODALITY_TRIGGERS: list[tuple[str, str, bool]] = [
    # (modality, pattern, case_sensitive)
    ("CT", r"\b(?:HRCT|CECT|NCCT|NECT)\b", False),
    # Case-insensitive: "ct" and "mr" are not English words, and the anchor
    # already requires the word "format" beside them.
    ("CT", r"\bCT\b", False),
    ("MR", r"\bMRI?\b", False),
    ("MR", r"\bmagnetic\s+resonance\b", False),
    # These two stay case-sensitive whatever the anchor says: `mg` is a dose
    # and `us` is a pronoun -- "give us the format" is not an ultrasound.
    ("US", r"\b(?:USG|US)\b", True),
    ("US", r"\b(?:ultra\s?sound|ultrasonograph\w*|sonograph\w*|doppler)\b", False),
    ("MG", r"\bMG\b", True),
    ("MG", r"\bmammograph\w*\b", False),
    ("XA", r"\bXA\b", False),
    ("XA", r"\bangiograph\w*\b", False),
    # DX and CR are both plain radiography and share templates -- the corpus
    # files them together and so does the miner, so DX resolves to CR rather
    # than to a template set that does not exist.
    ("CR", r"\b(?:DX|CR)\b", False),
    ("CR", r"\b(?:x\s?-?\s?ray|radiograph\w*)\b", False),
]

# The noun that makes it an instruction rather than a mention.
_ANCHOR = re.compile(r"\b(?:format|template|proforma|report\s+format)\b", re.I)

# What may sit in front of the modality and still be part of the instruction,
# so the whole phrase is removed rather than leaving "refer the" behind.
_LEAD = re.compile(
    r"(?:\b(?:please|kindly)\s+)?"
    r"\b(?:refer(?:\s+to)?|use|using|apply|follow|as\s+per|make|create|generate|give)\b"
    r"(?:\s+(?:me|it|this|the|a|an|in|into|with))*\s*$",
    re.I,
)

# How far before the anchor a modality may sit and still belong to it.
WINDOW = 60


@dataclass
class Trigger:
    """A spoken request for a report in a named format."""

    modalities: list[str]
    matched: str                    # the phrase as the doctor said it
    transcript: str                 # the dictation with the instruction removed
    spans: list[tuple[int, int]] = field(default_factory=list)

    @property
    def modality(self) -> str | None:
        return self.modalities[0] if len(self.modalities) == 1 else None

    @property
    def ambiguous(self) -> bool:
        return len(self.modalities) > 1


def _modalities_in(text: str) -> list[str]:
    """Every modality named in a fragment, in the order they appear."""
    hits: list[tuple[int, str]] = []
    for modality, pattern, case_sensitive in MODALITY_TRIGGERS:
        for m in re.finditer(pattern, text, 0 if case_sensitive else re.I):
            hits.append((m.start(), modality))
    hits.sort()
    seen, ordered = set(), []
    for _, modality in hits:
        if modality not in seen:
            seen.add(modality)
            ordered.append(modality)
    return ordered


def find(transcript: str) -> Trigger | None:
    """Locate a format instruction, or None if the doctor did not ask for one.

    Returns the modalities named, the phrase matched, and the transcript with
    that phrase cut out. A dictation naming two formats -- "refer the CR or MR
    format" -- comes back with both, and the caller asks rather than picking.
    """
    if not transcript:
        return None

    modalities: list[str] = []
    spans: list[tuple[int, int]] = []
    matched: list[str] = []

    for anchor in _ANCHOR.finditer(transcript):
        start = max(0, anchor.start() - WINDOW)
        window = transcript[start:anchor.start()]
        found = _modalities_in(window)
        if not found:
            continue

        # The phrase begins at the first modality named in the window, pulled
        # back over any "refer the" that introduced it.
        first = min(
            (m.start() for _, pattern, cs in MODALITY_TRIGGERS
             for m in re.finditer(pattern, window, 0 if cs else re.I)),
            default=None,
        )
        if first is None:
            continue
        phrase_start = start + first
        lead = _LEAD.search(transcript[start:phrase_start])
        if lead:
            phrase_start = start + lead.start()

        for modality in found:
            if modality not in modalities:
                modalities.append(modality)
        spans.append((phrase_start, anchor.end()))
        matched.append(transcript[phrase_start:anchor.end()].strip())

    if not modalities:
        return None

    # Cut back to front so earlier offsets stay valid.
    stripped = transcript
    for begin, end in sorted(spans, reverse=True):
        stripped = stripped[:begin] + stripped[end:]
    stripped = re.sub(r"\s{2,}", " ", stripped)
    stripped = re.sub(r"\s+([.,;])", r"\1", stripped)
    # Cutting a trailing instruction leaves the stop that ended the sentence
    # before it beside the stop that ended the instruction.
    stripped = re.sub(r"([.,;])[\s.,;]*[.,;]", lambda m: m.group(1), stripped)
    # A dictation that was only an instruction leaves nothing behind, and the
    # leading punctuation of the sentence it was cut from would look like a
    # transcription fault.
    stripped = re.sub(r"^[\s.,;:-]+", "", stripped).strip()

    log.info("format requested: %s (%r)", "/".join(modalities), matched[0][:50])
    return Trigger(modalities=modalities, matched=matched[0],
                   transcript=stripped, spans=spans)
