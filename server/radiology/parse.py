"""Splits a report -- filed or generated -- into titled sections.

One parser, used in both directions. The miner runs it over the department's
644 existing reports to learn what sections they use, and the validator runs it
over what the model produced to check the shape came back intact. Two parsers
would eventually disagree about what counts as a heading, and the disagreement
would surface as a template that can be written but never matched.

The department's own section vocabulary, counted over those 644 reports:

    IMPRESSION        310        CLINICAL PROFILE    78
    FINDINGS          176        FINDINGS AND IMPRESSION (merged)  25
    TECHNIQUE         101

Two facts about that corpus drive the design here. There is no "Clinical
History" -- it is CLINICAL PROFILE -- and there is no Recommendation section at
all: advice is the last line of the impression ("Suggest sputum AFB
evaluation."). Both are worth stating because the obvious guess is wrong in
both cases, and a template built from the guess would ask the doctor to fill in
sections the department does not use.

The third fact is the awkward one: 259 of the 644 have no headings whatsoever.
A plain chest radiograph is filed as seven sentences and then IMPRESSION. So a
parser that requires headings would reject 40% of the department's own work,
and `parse_report` falls back to reading position instead.
"""

from __future__ import annotations

import re

# Canonical section ids, in the order a report presents them. The ids are what
# templates and the model's JSON use; the titles are what the doctor reads.
CANONICAL_ORDER = ["clinical_profile", "technique", "findings", "impression"]

SECTION_TITLES = {
    "clinical_profile": "Clinical Profile",
    "technique": "Technique",
    "findings": "Findings",
    "impression": "Impression",
    "findings_and_impression": "Findings and Impression",
}

# Heading text as it appears in the corpus -> canonical id. Spelling and
# spacing variants are taken from the filed reports rather than invented.
HEADING_ALIASES: list[tuple[str, str]] = [
    (r"^FINDINGS?\s*(?:AND|&)\s*IMPRESSIONS?$", "findings_and_impression"),
    (r"^CLINICAL\s*(?:PROFILE|DETAILS?|HISTORY|INDICATION)$", "clinical_profile"),
    (r"^(?:C/O|H/O|PROFILE|INDICATION)$", "clinical_profile"),
    (r"^(?:TECHNIQUE|PROTOCOL|PROCEDURE)$", "technique"),
    (r"^(?:FINDINGS?|OBSERVATIONS?)$", "findings"),
    (r"^(?:IMPRESSION|CONCLUSION|OPINION)$", "impression"),
    (r"^(?:ADV|ADVICE|ADVISED|SUGGESTION)$", "impression"),
    (r"^COMPARISON$", "comparison"),
]

# A heading is a short run of capitals ending in a colon, at the start of a
# line. The length cap is what separates "IMPRESSION:" from a sentence that
# happens to contain a colon, and the corpus has plenty of the latter.
_HEADING = re.compile(r"^\s*([A-Za-z][A-Za-z &/\-\.]{1,38}?)\s*:\s*(.*)$")


def canonical_section(heading: str) -> str | None:
    """Map a raw heading to a canonical id, or None if it is not a section.

    Returning None matters as much as returning an id. Ultrasound reports label
    each organ -- "LIVER:", "Gall bladder:" -- and those are fields inside the
    findings, not sections of the report. Treating them as sections would turn
    one ultrasound abdomen template into twenty.
    """
    key = re.sub(r"\s+", " ", heading.strip().upper()).rstrip(":")
    for pattern, section in HEADING_ALIASES:
        if re.match(pattern, key):
            return section
    return None


def _clean(text: str) -> str:
    text = text.replace("\r", "\n").replace("﻿", "")
    text = re.sub(r"[ \t]+", " ", text)
    return text


def parse_report(raw: str) -> dict:
    """Split a report into {title, sections{id: text}, field_labels, headings}.

    `field_labels` carries the organ labels found inside the findings of an
    ultrasound report. They are the department's checklist for that study --
    liver, CBD, portal vein, gall bladder, spleen, pancreas, kidneys, bladder --
    and the mapper is told about them so a dictated liver finding lands on the
    liver line rather than at the top of a paragraph.
    """
    text = _clean(raw)
    lines = [l.rstrip() for l in text.split("\n")]

    title = None
    sections: dict[str, list[str]] = {}
    headings: list[str] = []
    field_labels: list[str] = []

    current: str | None = None
    preamble: list[str] = []

    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue

        m = _HEADING.match(stripped)
        if m:
            heading, rest = m.group(1), m.group(2)
            section = canonical_section(heading)
            if section:
                headings.append(re.sub(r"\s+", " ", heading.strip().upper()))
                current = section
                sections.setdefault(current, [])
                if rest.strip():
                    sections[current].append(rest.strip())
                continue
            # A labelled field rather than a section -- keep the label, and
            # keep the line with its text, because "LIVER: Normal in size" is
            # a finding and dropping it would lose the report.
            field_labels.append(heading.strip())
            if current:
                sections[current].append(stripped)
            else:
                preamble.append(stripped)
            continue

        if current:
            sections[current].append(stripped)
        else:
            preamble.append(stripped)

    # The title is the first preamble line that reads like a centred heading:
    # capitals, no colon. Everything else in the preamble is report body that
    # arrived before any heading did.
    body_before_headings: list[str] = []
    for line in preamble:
        if title is None and re.match(r"^[A-Z0-9][A-Z0-9 ()/,\.\-&+]{5,70}$", line) and ":" not in line:
            title = re.sub(r"\s+", " ", line)
        else:
            body_before_headings.append(line)

    # The headerless 40%. Everything before an IMPRESSION heading is findings,
    # whether or not anyone wrote "FINDINGS:" above it. Reading by position is
    # weaker than reading a heading, so it is only reached when there is no
    # heading to read.
    if body_before_headings:
        sections.setdefault("findings", [])
        sections["findings"] = body_before_headings + sections["findings"]

    return {
        "title": title,
        "sections": {k: "\n".join(v).strip() for k, v in sections.items() if any(v)},
        "field_labels": field_labels,
        "headings": headings,
    }


def sentences(text: str) -> list[str]:
    """Split a section into the lines a radiologist dictates one at a time.

    Newlines count as breaks as well as full stops, because the filed reports
    put each observation on its own line and frequently omit the stop at the
    end of it.
    """
    out = []
    for line in re.split(r"[\n\r]+", text or ""):
        for part in re.split(r"(?<=[.;])\s+", line):
            part = part.strip()
            if part:
                out.append(part)
    return out


def normalise_sentence(text: str) -> str:
    """A form two wordings of the same standard line share.

    Used to count how often a line appears across a department's reports.
    "Bilateral pleural spaces are  clear" and "Bilateral pleural spaces are
    clear." are the same statement typed twice, and counting them separately
    would make neither look standard.
    """
    text = re.sub(r"[^a-z0-9 ]+", " ", text.lower())
    return re.sub(r"\s+", " ", text).strip()


BULLET = "\u2022 "


def render_sections(template: dict, sections: dict[str, str]) -> dict[str, str]:
    """Lay each section out as its format asks: bullets, numbers or prose.

    Applied after the standard lines are added, so the department's own normals
    are bulleted alongside the dictated findings rather than trailing after
    them as a paragraph.

    Rendering only inserts markers and line breaks. It never joins two findings
    or splits one, because either would change what the report says about how
    many things were seen -- a list of four findings that renders as three is a
    lost finding, however tidy it looks.
    """
    rules = {s["id"]: s.get("render", "paragraph") for s in template.get("sections", [])}
    out = {}
    for section_id, text in sections.items():
        rule = rules.get(section_id, "paragraph")
        body = (text or "").strip()
        if not body or rule == "paragraph":
            out[section_id] = body
            continue

        items = [i for i in (_strip_marker(x) for x in _render_items(body)) if i]
        if len(items) < 2 and rule == "bullets":
            # One item is a sentence. A bullet in front of nothing else is a
            # marker pretending there is a list.
            out[section_id] = body
            continue

        if rule == "numbered":
            out[section_id] = "\n".join(f"{n}. {item}" for n, item in enumerate(items, 1))
        else:
            out[section_id] = "\n".join(f"{BULLET}{item}" for item in items)
    return out


_MARKER = re.compile(r"^\s*(?:[\u2022*\-\u2013\u2014]|\d+[.)])\s+")


def _strip_marker(line: str) -> str:
    """Drop a bullet or number the model wrote itself.

    Asked for one finding per line, a small model frequently writes the marker
    too. Rendering on top of that produces "1. - Findings suggestive of...",
    which reads as a fault in the tool rather than in the model.
    """
    return _MARKER.sub("", line).strip()


def _render_items(text: str) -> list[str]:
    """One item per line the model wrote, or per sentence if it wrote a block.

    A line break is trusted first because the prompt asks for one finding per
    line, and a radiologist's finding often contains a full stop inside it --
    "measuring 3.5 x 2.1 cm." Splitting such a line on the stop would invent a
    finding that was never dictated.
    """
    lines = [_strip_marker(l) for l in re.split(r"[\r\n]+", text) if l.strip()]
    if len(lines) > 1:
        return [l for l in lines if l]
    return [s for s in sentences(text) if s]


def format_report(sections: dict[str, str], order: list[str] | None = None,
                  titles: dict[str, str] | None = None) -> str:
    """Render sections back into the department's layout for insertion.

    Uppercase heading, colon, text on the following line -- copied from the
    filed reports rather than chosen, so what gets pasted into the PACS report
    box looks like every other report in the system.
    """
    order = order or CANONICAL_ORDER
    out: list[str] = []
    for section in order:
        text = (sections.get(section) or "").strip()
        if not text:
            continue
        title = (titles or {}).get(section) or SECTION_TITLES.get(section) or \
            section.replace("_", " ")
        out.append(f"{title.upper()}:")
        out.append(text)
        out.append("")
    return "\n".join(out).strip()
