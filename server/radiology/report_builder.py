"""Turns a corrected dictation into a filled report template.

The job is sorting, with a narrow licence to tidy. The doctor's findings go
into the sections the template defines, in the doctor's own words, with filler
removed and sentences finished. Nothing else -- and specifically not the two
things a language model is best at, which are filling a gap plausibly and
making a hedged statement sound decided.

`note_builder.py` solves the same shape of problem for SOAP notes and solves it
by forbidding rewording outright: every sentence it emits must be findable
verbatim in the transcript. That is the stronger guarantee and it is not
available here. A radiologist dictates in fragments -- "tree in bud nodules
right upper lobe and both lower lobes, bronchial wall thickening" -- and a
report that pasted those fragments under a heading would not be a report. The
specification asks for grammar and formatting to be improved.

So the guarantee moves from the prompt to the checks. The prompt asks for
sorting and light repair; `validate.py` then confirms that every number,
measurement, vertebral level, side and negation in the output was in the input,
and that every sentence still traces back to something dictated. The model is
given room to write a sentence and no room to introduce a fact.

Three further things carry weight:

  The schema is built from the template, so decoding is constrained by a
  grammar to exactly the sections that template defines. A model cannot invent
  a "Recommendation" section for a department that does not use one -- not
  because it was asked not to, but because those tokens are masked.

  The exemplar is the department's own closest report, retrieved from the 600
  filed ones. Showing a model what a chest report looks like here beats any
  amount of describing it, and it is why the output reads like the rest of the
  archive.

  An empty section is a correct answer, said twice in the prompt, because the
  failure everything else guards against begins with a model that would rather
  write something than leave a heading bare.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import time
from pathlib import Path

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llm_provider import LLMUnavailable, get_provider  # noqa: E402

from . import registry, scaffold, validate  # noqa: E402
from .parse import SECTION_TITLES, render_sections  # noqa: E402

NL = chr(10)

log = logging.getLogger(__name__)

ReportUnavailable = LLMUnavailable

# Characters of exemplar to show. Two reports at ~1200 characters plus the
# transcript sits inside an 8k context with room for the answer; more exemplar
# buys diminishing style guidance and costs CPU seconds on every dictation.
EXEMPLAR_CHARS = 1200


def _env(key: str, default: str) -> str:
    value = os.getenv(key)
    return value if value else default


_SYSTEM = """You are a radiology reporting assistant. A radiologist has dictated their findings while reading a scan. You sort what they said into the sections of the department's report template.

You are ORGANISING the radiologist's findings. You are not interpreting the scan.

You MUST NOT:
- add any finding, measurement, or diagnosis the radiologist did not dictate
- change any number, measurement, or size
- change any side: right must stay right, left must stay left, bilateral must stay bilateral
- change any vertebral level: T3 must stay T3, L4 must stay L5 only if dictated so
- change any anatomical location: right upper lobe must not become right lower lobe
- turn a negative statement positive: "no pleural effusion" means there is NO effusion
- add a recommendation, follow-up, or further test the radiologist did not ask for

You MAY:
- put each dictated finding under the correct section heading
- complete the radiologist's fragments into whole sentences using their own words
- remove filler words, repetitions, and false starts
- resolve a spoken self-correction: "T4, sorry, T3" means T3 only
- fix grammar, punctuation and capitalisation

If the radiologist said nothing that belongs in a section, return an empty string for that section. An empty section is CORRECT. Never fill a section to make the report look complete.

Every finding the radiologist dictated must appear somewhere in your answer. Leaving one out is the one mistake you must not make: a dropped finding is a lesion missing from a patient's record. If you are unsure which section a finding belongs in, put it in Findings.

Write in the style of the example report, but write ONLY what this radiologist dictated. The example shows you the department's wording and layout. It is NOT a source of findings. Do not copy findings from it."""


def _schema(template: dict) -> dict:
    """A JSON schema with exactly this template's sections.

    Every section is required so the model must answer for each one -- with an
    empty string where the doctor said nothing, which is a different and more
    honest answer than omitting the key.
    """
    properties = {s["id"]: {"type": "string"} for s in template["sections"]}
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def _render_exemplar(exemplar: dict | None, template: dict) -> str:
    """The chosen report as plain text, or "" if there is none."""
    if not exemplar:
        return ""
    parts = []
    for section in template["sections"]:
        text = exemplar["sections"].get(section["id"], "")
        if text:
            parts.append(f"{section['title'].upper()}:\n{text.strip()}")
    return "\n\n".join(parts)[:EXEMPLAR_CHARS]


def _style_sample(exemplar: dict | None, template: dict) -> str:
    """The example's findings and impression as prose, with no headings.

    `_render_exemplar` lays the example out as a report -- CLINICAL PROFILE,
    TECHNIQUE, FINDINGS, IMPRESSION -- which is right for the mined templates,
    whose prompts were built and measured alongside it.

    On an authored format with a 3B model it backfires, and measurably: shown
    a shoulder MRI report laid out that way, the model reproduced the layout
    rather than the wording. The dictated history went under FINDINGS, the
    findings went under IMPRESSION, and Clinical Profile and Technique came
    back empty -- because the example's clinical profile was one short line
    and its technique was a single sentence, so the model matched the shape it
    could see instead of answering the question it was asked.

    Without the headings there is no shape to copy, and what is left is the
    thing the example is actually for: how this department words a finding.
    Clinical profile and technique are dropped as well -- they are the most
    boilerplate-like text in a report and therefore the most tempting to lift
    whole, and they are the two sections where lifting is most harmful,
    because they assert facts about this patient and this scan.
    """
    if not exemplar:
        return ""
    parts = []
    for key in ("findings", "impression", "findings_and_impression"):
        text = (exemplar.get("sections", {}).get(key) or "").strip()
        if text:
            parts.append(text)
    return (NL + NL).join(parts)[:EXEMPLAR_CHARS]


def _style_block(sample: str, template: dict) -> str:
    if not sample:
        return ""
    return (
        f"{NL}{NL}HOW THIS DEPARTMENT WORDS A {template['name'].upper()} REPORT."
        f"{NL}These sentences are from a different patient. Copy the phrasing and the "
        f"level of detail. Do NOT copy any finding, and do NOT copy which section "
        f"anything went in -- decide that from what this radiologist dictated:"
        f"{NL}-----{NL}{sample}{NL}-----"
    )


def _exemplar_block(exemplar: str, template: dict) -> str:
    if not exemplar:
        return ""
    return (
        f"\n\nEXAMPLE of how this department writes a {template['name']} report.\n"
        f"Copy its WORDING STYLE and layout only. Its findings belong to a different "
        f"patient and must NOT appear in your answer:\n"
        f"-----\n{exemplar}\n-----"
    )


def _user_prompt(template: dict, transcript: str, detection: dict | None,
                 exemplar: str = "", style: str = "") -> str:
    sections = "\n".join(
        f'  "{s["id"]}": {_section_guidance(s["id"], template)}'
        for s in template["sections"]
    )

    header = f"EXAMINATION: {template['name']}"
    if detection and detection.get("examination"):
        header = f"EXAMINATION: {detection['examination']}"

    labels = ""
    if template.get("field_labels"):
        labels = (
            "\n\nThis department's report for this study lists these structures in the "
            "findings: " + ", ".join(template["field_labels"]) +
            ".\nMention a structure only if the radiologist said something about it."
        )

    return (
        f"{header}\n\n"
        f"WHAT THE RADIOLOGIST DICTATED:\n-----\n{transcript.strip()}\n-----"
        f"{_style_block(style, template) if style else _exemplar_block(exemplar, template)}"
        f"{labels}\n\n"
        f"Sort the dictation into these sections and return JSON with exactly these keys:\n"
        f"{sections}\n\n"
        f"Return only the JSON object."
    )


def _section_guidance(section_id: str, template: dict) -> str:
    """What to put in a section, in the department's own words where they gave
    them. An authored format carries its instruction in brackets -- "grouped by
    region if multiple areas mentioned" -- and that is passed through rather
    than paraphrased."""
    for section in template.get("sections", []):
        if section["id"] != section_id:
            continue
        note = (section.get("guidance") or "").strip()
        render = section.get("render", "paragraph")
        base = _DEFAULT_GUIDANCE.get(
            section_id, f"content for {section.get('title', section_id)}")
        parts = [base]
        if note:
            parts.append(note)
        if render in ("bullets", "numbered"):
            parts.append("list EVERY one the radiologist dictated, each on its own "
                         "line separated by a newline, and do not write a bullet or "
                         "number yourself")
        return ". ".join(parts)
    return _DEFAULT_GUIDANCE.get(section_id, f"content for {section_id}")


_DEFAULT_GUIDANCE = {
        "clinical_profile": "the clinical history or complaint, only if the radiologist gave one",
        # Described rather than merely permitted. "only if the radiologist
        # described it -- otherwise empty string" put the emphasis on the
        # omission, and a 3B model reading it alongside a system prompt that
        # says an empty section is CORRECT returned "" for a dictation whose
        # third and fourth sentences were "Multi-planar, multi-sequence MRI of
        # the right shoulder was performed without intravenous contrast" and
        # "Sequences include T1, T2 and PD fat saturated images in axial,
        # sagittal and coronal planes". Naming the vocabulary -- planes,
        # sequences, phases, contrast -- is what makes those sentences
        # findable; the test for emptiness comes last rather than first.
        "technique": ("how the scan was taken, in the radiologist's own words: the planes "
                      "imaged, the sequences or phases used, and whether contrast was given. Every sentence describing how the study was "
                      "performed belongs here rather than in findings, which is for what "
                      "the scan showed. Empty string only if they said nothing at all "
                      "about how it was done"),
        "findings": "what the radiologist observed on the scan, in their own words",
        "impression": ("the radiologist's conclusion, only if they stated one. Include their "
                       "own advice sentence here if they gave one"),
        "findings_and_impression": "the observations and the conclusion, as the radiologist gave them",
        "comparison": "comparison with prior imaging, only if mentioned",
    "patient_information": "patient details, only if the radiologist gave them",
    "clinical_indication": "why the scan was requested, only if stated",
    "sequences_performed": "the sequences used, only if the radiologist described them",
    "contrast_details": "contrast agent, route and volume, only if stated",
    "examination": "the examination performed",
    "recommendation": "follow-up the radiologist asked for, only if they asked for one",
}


def _extract_json(raw: str) -> dict:
    """Locate a JSON object in the response.

    Grammar-constrained decoding on llama.cpp makes this redundant; the Ollama
    path, where `format=json` is advisory, is why it stays.
    """
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.MULTILINE).strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError(f"no JSON object in model response: {raw[:200]!r}")
    return json.loads(text[start:end + 1])


_SENTENCE = re.compile(r"[^.;\n]+")

# A model told to leave a section empty will often explain that it is empty
# instead -- "The radiologist did not provide an impression." Observed from
# Qwen2.5-3B on the second test dictation. It is a statement about the
# dictation rather than about the patient, and a sentence like that under
# IMPRESSION is worse than a blank one: it is text where a doctor expects a
# finding, and it survives a skim.
# Defined in validate.py, which also flags one of these arriving among real
# sentences rather than instead of them.
_META = validate.COMMENTARY


def _strip_echoed_headings(sections: dict[str, str], template: dict) -> dict[str, str]:
    """Remove a heading the model repeated inside its own section.

    Asked for the examination, a small model answers "EXAMINATION: X-Ray
    Chest". The heading is added by the renderer, so leaving it produces
    "EXAMINATION:\nEXAMINATION: X-Ray Chest".
    """
    titles = {s["id"]: s["title"] for s in template.get("sections", [])}
    out = {}
    for section_id, text in sections.items():
        body = (text or "").strip()
        title = titles.get(section_id, "")
        if title:
            body = re.sub(rf"^\s*{re.escape(title)}\s*:\s*", "", body, flags=re.I)
        out[section_id] = body
    return out


def _drop_meta_commentary(sections: dict[str, str]) -> dict[str, str]:
    """Blank any section that only describes its own emptiness.

    Only when *every* sentence is commentary. A section that reports a real
    finding and then adds a remark keeps both, and the remark is left for
    provenance to flag -- silently deleting from a section that has content is
    an edit to a clinical document, which is the thing this codebase does not
    do behind the doctor's back.
    """
    cleaned = {}
    for section, text in sections.items():
        sentences = [s.strip() for s in _SENTENCE.findall(text or "") if s.strip()]
        if sentences and all(_META.search(s) for s in sentences):
            log.info("dropped commentary from %s: %r", section, text.strip()[:80])
            cleaned[section] = ""
        else:
            cleaned[section] = text
    return cleaned


def _trace(transcript: str, sections: dict[str, str]) -> dict[str, list[dict]]:
    """Link each generated sentence back to the dictation it came from.

    Character offsets into the transcript rather than a copy of the text, so
    the review window can highlight the source and, once the recorder keeps
    word timings, the audio can be sought to it. Traceability is what makes a
    generated clinical document auditable instead of merely plausible.
    """
    said = [(m.start(), m.end(), m.group(0)) for m in _SENTENCE.finditer(transcript) if m.group(0).strip()]
    trace: dict[str, list[dict]] = {}

    for section, text in sections.items():
        if not text or not text.strip():
            continue
        entries = []
        for sentence in _SENTENCE.findall(text):
            sentence = sentence.strip()
            if len(sentence) < 12:
                continue
            words = set(re.findall(r"[a-z]{4,}", sentence.lower()))
            if not words:
                continue
            best, best_score = None, 0.0
            for start, end, source in said:
                source_words = set(re.findall(r"[a-z]{4,}", source.lower()))
                if not source_words:
                    continue
                score = len(words & source_words) / len(words)
                if score > best_score:
                    best, best_score = (start, end, source), score
            if best and best_score >= 0.4:
                entries.append({
                    "sentence": sentence,
                    "source": best[2].strip(),
                    "start": best[0],
                    "end": best[1],
                    "match": round(best_score, 2),
                })
        if entries:
            trace[section] = entries
    return trace


# How this department writes a conclusion, counted over the 603 filed reports:
# "suggestive of" 70, "reveals" 46, "likely" 5, "consistent with" 5,
# "features of" 2. A sentence carrying one of these is an interpretation, not
# an observation, and belongs under IMPRESSION wherever in the dictation it was
# spoken.
_CONCLUSION = re.compile(
    r"\b(?:suggestive\s+of|suggestive|features?\s+of|consistent\s+with|in\s+favou?r\s+of"
    r"|possibility\s+of|likely|probably|impression\s+is|s/o\b|diagnos(?:is|tic)\s+of"
    r"|represents?\b|compatible\s+with|indicative\s+of)",
    re.I,
)


def _split_impression(sections: dict[str, str]) -> dict[str, str]:
    """Move the doctor's conclusion out of the findings and into the impression.

    A radiologist dictates in one breath -- observations, then what they mean --
    and a small model routinely files the whole thing under FINDINGS because
    that is where the sentences started. The result is a report with an empty
    impression and a conclusion buried at the end of a paragraph of
    observations, which is the one part a referring clinician reads.

    Only sentences carrying the department's own conclusion wording move, and
    only into an impression the model left empty. If it already wrote one, it
    made a judgement about the split and this does not overrule it.

    Nothing is invented and nothing is dropped: the sentence is the doctor's
    own, and it is relocated rather than rewritten.
    """
    findings = (sections.get("findings") or "").strip()
    impression = (sections.get("impression") or "").strip()
    if not findings or impression or "impression" not in sections:
        return sections

    lines = [s.strip() for s in re.split(r"(?<=[.;])\s+|\n+", findings) if s.strip()]
    if len(lines) < 2:
        return sections

    # Only a trailing run of conclusions moves. A conclusion in the middle with
    # observations after it is a dictation whose order this code should not
    # second-guess.
    moved = []
    while lines and _CONCLUSION.search(lines[-1]):
        moved.insert(0, lines.pop())

    if not moved or not lines:
        return sections

    log.info("moved %d concluding sentence(s) from findings to impression", len(moved))
    sections = dict(sections)
    sections["findings"] = " ".join(lines)
    sections["impression"] = " ".join(moved)
    return sections


def _patient_header(study: dict | None) -> str:
    """The patient line, as the department's own reports lay it out.

    Their filed reports carry Patient ID / Name / Age / Sex / Accession Number
    / Referring Physician / Study Date, so that is the order used here.
    """
    if not study:
        return ""
    name = study.get("patient_name") or ""
    age, sex = study.get("age") or "", study.get("sex") or ""
    sex = {"M": "Male", "F": "Female"}.get(sex.upper(), sex)

    lines = []
    who = name
    bracket = " / ".join(b for b in (age, sex) if b)
    if bracket:
        who = f"{who} ({bracket})" if who else f"({bracket})"
    if who:
        lines.append(who)
    for label, key in (("Patient ID", "patient_id"),
                       ("Accession Number", "accession_number"),
                       ("Referring Physician", "referring_physician"),
                       ("Study Date", "study_date")):
        value = (study.get(key) or "").strip()
        if value:
            lines.append(f"{label}: {value}")
    return "\n".join(lines)


def _examination_line(study: dict | None) -> str:
    if not study:
        return ""
    described = (study.get("study_description") or study.get("series_description") or "").strip()
    if described:
        return described
    parts = [study.get("modality") or "", study.get("body_part") or ""]
    return " ".join(p for p in parts if p).strip()


def patient_header(study: dict | None) -> str:
    """The block that identifies whose report this is.

    Every report carries it and no format has to ask for it. The seven
    authored formats begin at Clinical Profile, which is right for what a
    radiologist dictates and leaves the report itself anonymous -- findings
    and an impression, with nothing on the page saying which patient they
    belong to. A report that cannot be matched to a patient is not a report.

    It is copied out of the scan header, so it is not editable and not run
    past the guards: there is no dictation for it to be traceable to, and the
    failure it exists to prevent -- a report filed against the wrong patient
    -- is not one that retyping a name would catch.
    """
    if not study:
        return ""
    lines = [_patient_header(study)]
    examination = _examination_line(study)
    if examination:
        lines.append(f"Examination: {examination}")
    return NL.join(line for line in lines if line.strip())


# Sections that describe the study rather than the patient's findings. They are
# filled from the scan header because that is where the answer is -- asking the
# radiologist to dictate their own patient's name is asking them to read it off
# the screen and say it out loud, which is the work this tool removes.
_FROM_STUDY = {
    "patient_information": _patient_header,
    "patient_details": _patient_header,
    "examination": _examination_line,
}


def _fill_from_study(sections: dict[str, str], template: dict,
                     study: dict | None) -> tuple[dict[str, str], list[str]]:
    """Fill the study-derived sections. Returns the sections and which were filled.

    Only ever fills a section the model left empty. A radiologist who dictated
    a patient detail themselves has said something the header did not, and
    overwriting it with the header would be the tool contradicting the doctor.
    """
    if not study:
        return sections, []

    filled = []
    out = dict(sections)
    for section in template.get("sections", []):
        builder = _FROM_STUDY.get(section["id"])
        if builder is None or (out.get(section["id"]) or "").strip():
            continue
        value = builder(study)
        if value:
            out[section["id"]] = value
            filled.append(section["id"])
    if filled:
        log.info("filled %s from the scan header", ", ".join(filled))
    return out, filled


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z]{4,}", (text or "").lower()))


def _drop_exemplar_leakage(sections: dict[str, str], exemplar: str,
                           transcript: str) -> dict[str, str]:
    """Remove sentences that came from the example rather than the dictation.

    Observed on the fifth test dictation: the doctor said "fever and chronic
    cough for three weeks" and the model filed "H/O cough with expectoration."
    under Clinical Profile -- a sentence copied out of the department's
    tuberculosis report, describing a different patient.

    This is the specific danger of showing the model a real report. The example
    exists to supply house phrasing, and a model given a well-written sentence
    in the right register will reach for it when the doctor left a section
    empty. Provenance already flags such a sentence; this removes it, because a
    sentence demonstrably copied from another patient's record is not an
    ambiguity for the doctor to weigh.

    The test is deliberately narrow: the sentence must closely match the
    example *and* be unsupported by the dictation. A finding the doctor
    genuinely dictated that happens to resemble the example -- which is likely,
    since it is the same examination -- keeps its support and stays.
    """
    if not exemplar:
        return sections

    exemplar_sentences = [s.strip() for s in _SENTENCE.findall(exemplar) if len(s.strip()) > 20]
    if not exemplar_sentences:
        return sections

    said = _words(transcript)
    said_sentences = [x.strip() for x in _SENTENCE.findall(transcript) if x.strip()]
    cleaned = {}
    for section, text in sections.items():
        if not text or not text.strip():
            cleaned[section] = text
            continue
        kept = []
        for raw in re.split(r"(?<=[.;])\s+", text.strip()):
            sentence = raw.strip()
            if not sentence:
                continue
            words = _words(sentence)
            if not words:
                kept.append(sentence)
                continue

            borrowed_from = max(
                (len(words & _words(candidate)) / len(words)
                 for candidate in exemplar_sentences), default=0.0)

            # The original test: the dictation as a whole does not support the
            # sentence, and the example closely does.
            unsupported = len(words & said) / len(words) < 0.5
            if unsupported and borrowed_from > 0.7:
                log.warning("dropped a sentence copied from the example report "
                            "(%s): %r", section, sentence[:70])
                continue

            # And the one it missed. On the same examination the example and
            # the dictation share vocabulary by definition -- both describe an
            # MRI shoulder, its planes and its sequences -- so a technique line
            # lifted whole out of another patient's report scored 0.55 against
            # the dictation and was kept, asserting that patient's scan
            # parameters as this one's.
            #
            # Word overlap with the *whole* transcript is the wrong comparison
            # there. Against individual dictated sentences it is decisive: the
            # copied line matched the example at 1.00 and the closest thing the
            # doctor actually said at 0.36.
            closest_said = max(
                (len(words & _words(candidate)) / len(words)
                 for candidate in said_sentences), default=0.0)
            if borrowed_from >= 0.85 and closest_said < 0.7:
                log.warning("dropped a near-verbatim copy of the example (%s), "
                            "%.2f example vs %.2f dictated: %r",
                            section, borrowed_from, closest_said, sentence[:70])
                continue

            kept.append(sentence)
        cleaned[section] = " ".join(kept).strip()
    return cleaned


def _drop_duplicated_impression(sections: dict[str, str]) -> dict[str, str]:
    """Blank an impression that merely repeats the findings.

    Observed on the third test dictation: the doctor gave no impression, and
    the model filled the section with the findings paragraph word for word. An
    impression is a conclusion drawn from the findings, so one identical to
    them is not a conclusion -- it is a section filled because it was there,
    which is the behaviour the whole prompt argues against.

    Only near-identity counts. An impression that legitimately reuses the
    doctor's wording while summarising is shorter than what it summarises, and
    keeps its place.
    """
    findings = (sections.get("findings") or "").strip()
    impression = (sections.get("impression") or "").strip()
    if not findings or not impression:
        return sections

    a, b = _words(findings), _words(impression)
    if not b:
        return sections
    overlap = len(a & b) / len(b)
    length_ratio = len(impression) / max(len(findings), 1)
    if overlap > 0.9 and length_ratio > 0.8:
        log.warning("blanked an impression that repeated the findings verbatim")
        sections = dict(sections)
        sections["impression"] = ""
    return sections


def _borrowed_terms(sections: dict[str, str], exemplar: str, transcript: str) -> list[tuple[str, str]]:
    """Clinical words taken from the example report rather than the dictation.

    Sentence-level leak detection misses the hybrid, which is what the model
    actually produces once it has been told not to copy: the doctor said "fever
    and chronic cough for three weeks", the example said "H/O cough with
    expectoration", and the report says "Cough with expectoration for three
    weeks." Enough of that sentence is genuinely dictated to pass provenance
    and pass the whole-sentence check, and it still asserts a productive cough
    the patient was never described as having.

    So the comparison drops to the word. A word in both the report and the
    example, absent from the dictation, and not among the house-style words
    that appear in a sixth of all reports, came from the example. It is
    reported rather than deleted -- removing a word from the middle of a
    sentence leaves ungrammatical text in a clinical document, and the doctor
    can see the whole sentence and judge it.
    """
    if not exemplar:
        return []

    said = {registry.stem(w) for w in _words(transcript)}
    borrowed_from = {registry.stem(w) for w in _words(exemplar)}
    house = registry.boilerplate_words()

    found = []
    for section, text in sections.items():
        if not text or not text.strip():
            continue
        for word in sorted({registry.stem(w) for w in _words(text)}):
            if word in borrowed_from and word not in said and word not in house:
                found.append((section, word))
    return found


def build_report(transcript: str, template: dict, detection: dict | None = None,
                 exemplar_source: str | None = None, study: dict | None = None) -> dict:
    """Fill `template` from `transcript`. Raises ReportUnavailable if no LLM.

    `exemplar_source` names the filed report to model this one on; without it
    the closest match is used. The doctor can change it in the review window,
    which is why it is a parameter rather than always the best match: three
    tuberculosis reports sit in the archive and they are not interchangeable.
    """
    started = time.time()
    provider = get_provider()
    schema = _schema(template)

    # Exemplars are filed under the mined template ids -- MR_SHOULDER,
    # CT_CHEST -- because that is what they were mined against. An authored
    # format's id is MR_AUTHORED, which matches none of them, so the seven
    # formats the department actually uses were the only ones getting no
    # example at all: 605 filed reports in the library and every authored
    # report written with none of them in front of the model. It is why the
    # impression wording drifted from one run to the next.
    #
    # The examination is the same either way. Detection has already named the
    # mined template for this study, so that is what the examples are drawn
    # from, while the sections and their order stay the authored format's.
    exemplar_key = template["template_id"]
    if template.get("authored") and (detection or {}).get("template_id"):
        exemplar_key = detection["template_id"]

    matches = registry.find_exemplars(transcript, exemplar_key, limit=5)
    if template.get("authored"):
        log.info("style examples for %s taken from %s (%d found)",
                 template["template_id"], exemplar_key, len(matches))
    chosen = None
    if exemplar_source:
        chosen = next((e for e in registry.exemplars()
                       if e.get("source") == exemplar_source), None)
        if chosen is None:
            log.warning("no filed report named %r; using the closest match", exemplar_source)
    if chosen is None:
        chosen = matches[0] if matches else None

    exemplar = _render_exemplar(chosen, template)
    # An authored format is shown wording; a mined one is shown a report. See
    # `_style_sample` for why the difference is not cosmetic.
    style = _style_sample(chosen, template) if template.get("authored") else ""
    raw = provider.complete(
        _SYSTEM, _user_prompt(template, transcript, detection, exemplar, style),
        schema=schema,
    )
    data = _extract_json(raw)

    sections = {}
    for section in template["sections"]:
        value = data.get(section["id"], "")
        sections[section["id"]] = value.strip() if isinstance(value, str) else ""

    sections, from_study = _fill_from_study(sections, template, study)
    sections = _strip_echoed_headings(sections, template)
    sections = _drop_meta_commentary(sections)
    sections = _drop_exemplar_leakage(sections, exemplar, transcript)
    sections = _drop_duplicated_impression(sections)
    sections = _split_impression(sections)

    # Validated before the standard lines go in. They are the department's own
    # wording rather than anything the model produced, and running provenance
    # over them would flag every one of them as not traceable to the dictation
    # -- which is true, and is exactly why they are shown in a different colour
    # instead of being checked as if the doctor had said them.
    # The study-derived sections are held back from validation. They come from
    # the scan header rather than the dictation, so every check that compares
    # them against what the doctor said would flag them -- correctly, and
    # uselessly.
    checked = {k: v for k, v in sections.items() if k not in from_study}
    result = validate.validate(transcript, checked)
    for section, word in _borrowed_terms(sections, exemplar, transcript):
        result.add("borrowed_term", section,
                   f'"{word}" appears in the example report for this examination but was '
                   f'not dictated -- check that it describes this patient')

    # Traced before the standard lines are added, so the traceability panel
    # maps only what the doctor actually said.
    trace = _trace(transcript, sections)

    dictated = dict(sections)
    sections, templated = scaffold.apply(template, sections, transcript, chosen)
    sections = render_sections(template, sections)

    # A required section is satisfied by the department's standard wording as
    # well as by dictation -- a chest report with the standard normals in it is
    # a complete findings section, and asking the doctor to add something is
    # asking them to repeat the template.
    missing_required = [
        s["title"] for s in template["sections"]
        if s.get("required") and not sections.get(s["id"])
    ]

    elapsed = time.time() - started
    log.info("report built in %.1fs: %s (%d validation finding(s), %d standard line(s))",
             elapsed, template["template_id"], len(result.findings),
             sum(len(v) for v in templated.values()))

    return {
        "template_id": template["template_id"],
        "template_name": template["name"],
        "sections": sections,
        "dictated_sections": dictated,
        "templated_lines": templated,
        "from_study": from_study,
        "exemplar_source": (chosen or {}).get("source"),
        "exemplar_choices": [e.get("source") for e in matches],
        "section_order": [s["id"] for s in template["sections"]],
        "section_titles": {s["id"]: s["title"] for s in template["sections"]},
        "validation": result.as_dict(),
        "flagged_sections": sorted(result.flagged_sections),
        "missing_required": missing_required,
        "trace": trace,
        "transcript": transcript,
        "elapsed_s": round(elapsed, 2),
        "backend": provider.name,
    }


def health() -> dict:
    try:
        provider = get_provider()
        return {"ok": True, "backend": provider.name, **registry.health()}
    except LLMUnavailable as exc:
        return {"ok": False, "reason": str(exc), **registry.health()}
