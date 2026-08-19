"""Completes a report with the department's standard lines.

A radiologist dictates what is abnormal. The rest of the report -- "Bilateral
pleural spaces are clear", "Visualized part of the spine appears normal" -- is
assumed, and typing it every time is the work this tool exists to remove. So
the dictated findings are placed first and the standard lines for that
examination are added after them.

Those lines are clinical assertions the doctor did not make out loud, and that
is the whole risk. Two things contain it.

**Nothing is added about a structure the doctor mentioned.** If the dictation
says "bronchial wall thickening", the line "Tracheo bronchial tree appears
normal" is dropped rather than appended -- otherwise the report would contradict
itself in the department's own words, and the contradiction would read as
though both statements had been checked. Suppression is keyed on anatomy, so
mentioning a structure at all is enough to hand it back to the doctor.

**Every added line is reported as added.** `apply` returns which lines came
from the template, the review window shows them in a different colour against
what was dictated, and the doctor deletes what does not apply. A standard line
the doctor cannot distinguish from their own words is one they cannot check.

The lines themselves are mined by frequency in `scripts/mine_reports.py`,
which is what separates the department's standard wording from the findings of
whichever patient the example report happens to describe.
"""

from __future__ import annotations

import logging
import re

from . import registry
from .parse import normalise_sentence, sentences

log = logging.getLogger(__name__)

# Words that describe a structure being unremarkable rather than naming the
# structure. Stripped before a standard line is matched against the dictation,
# so "Bilateral pleural spaces are clear" is matched on "pleural spaces" and
# not on "clear" -- which would collide with "both lung fields are clear" and
# suppress half the checklist.
_NORMALITY = {
    "appear", "appears", "appeared", "normal", "normally", "clear", "evidence",
    "seen", "noted", "rest", "part", "parts", "visualized", "visualised",
    "present", "acute", "significant", "obvious", "abnormality", "abnormalities",
    "unremarkable", "within", "limits", "study", "reveals", "showing", "shows",
    "there", "other", "otherwise", "grossly", "well", "size", "shape",
    # Laterality names which side, not which structure. Left in, "Bilateral
    # pleural spaces are clear" was suppressed by a dictation that said
    # "bilateral lower lobes" -- the doctor had said nothing about the pleura,
    # and the report lost a line it should have carried.
    "bilateral", "both", "right", "left",
}


def _anatomy(line: str) -> set[str]:
    """The structures a standard line is making a statement about."""
    words = re.findall(r"[a-z]{4,}", line.lower())
    return {registry.stem(w) for w in words if w not in _NORMALITY}


def _mentioned(transcript: str) -> set[str]:
    return {registry.stem(w) for w in re.findall(r"[a-z]{4,}", transcript.lower())}


def standard_lines(template: dict, section: str, exemplar: dict | None = None) -> list[str]:
    """The department's standard lines for one section of this examination.

    When an example report is given, its wording and ordering win for any line
    the two have in common. That is what makes "based on CT__koch.doc" mean
    something: the same statement is written slightly differently across the
    archive, and the report should read like the one it was modelled on.
    """
    lines = list((template.get("standard_lines") or {}).get(section, []))
    if not exemplar:
        return lines

    exemplar_lines = sentences((exemplar.get("sections") or {}).get(section, ""))
    by_norm = {normalise_sentence(l): l.strip() for l in exemplar_lines}

    ordered, remaining = [], []
    for line in lines:
        match = by_norm.get(normalise_sentence(line))
        (ordered if match else remaining).append(match or line)

    # Lines the example happens not to contain still belong to the examination,
    # so they follow rather than being dropped.
    return ordered + remaining


def apply(template: dict, sections: dict[str, str], transcript: str,
          exemplar: dict | None = None) -> tuple[dict[str, str], dict[str, list[str]]]:
    """Add the standard lines. Returns (sections, lines added per section)."""
    said = _mentioned(transcript)
    out = dict(sections)
    added: dict[str, list[str]] = {}

    for section in sections:
        candidates = standard_lines(template, section, exemplar)
        if not candidates:
            continue

        existing = {normalise_sentence(s) for s in sentences(sections.get(section, ""))}
        keep = []
        for line in candidates:
            if normalise_sentence(line) in existing:
                continue
            overlap = _anatomy(line) & said
            if overlap:
                log.debug("standard line suppressed, %s was dictated: %r",
                          "/".join(sorted(overlap)), line[:60])
                continue
            keep.append(line)

        if not keep:
            continue

        body = (out.get(section) or "").strip()
        out[section] = "\n".join(([body] if body else []) + keep)
        added[section] = keep

    if added:
        log.info("added %d standard line(s) from the template",
                 sum(len(v) for v in added.values()))
    return out, added
