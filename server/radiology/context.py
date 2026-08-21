"""Works out which examination is being reported, and how sure it is.

Four sources, in the order the specification asks for and for the reason it
gives: the closer a source sits to the scanner, the less room it leaves for
interpretation.

  1. DICOM metadata      Modality and BodyPartExamined are recorded by the
                         equipment. Nothing downstream beats them.
  2. Viewer context      Which study the doctor currently has open.
  3. The dictation       "HRCT of the chest shows..." -- what the doctor says
                         about the study, which is reliable when said and
                         absent when not.
  4. Configured default  Only if one is set.

The output is deliberately not a single answer. `detect` returns the ranked
candidates with the evidence behind each, and the caller decides whether the
margin is wide enough to proceed. A detector that always returns one answer
gives the pipeline nothing to be uncertain with, and being able to stop and ask
is the whole safety mechanism here: mistaking a CT chest for an HRCT chest
produces a report that is wrong in a way that reads perfectly.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from . import registry, taxonomy

log = logging.getLogger(__name__)

# How much better the leading candidate must be before it is taken without
# asking. Tuned to be cautious: the cost of a confirmation prompt is one click,
# and the cost of silently reporting on the wrong template is a wrong document
# in a patient's record.
CONFIDENT_MARGIN = 0.25
CONFIDENT_FLOOR = 0.55


@dataclass
class Candidate:
    template_id: str
    name: str
    score: float
    evidence: list[str] = field(default_factory=list)


@dataclass
class Detection:
    """What the examination is, how sure we are, and why."""

    candidates: list[Candidate]
    modality: str | None
    body_part: str | None
    contrast: str | None
    examination: str
    source: str                     # dicom | viewer | dictation | corpus | none
    needs_confirmation: bool
    reason: str | None = None
    inferred_from: str | None = None    # the filed report it was recognised by

    @property
    def template_id(self) -> str | None:
        return self.candidates[0].template_id if self.candidates else None

    @property
    def confidence(self) -> float:
        return self.candidates[0].score if self.candidates else 0.0

    def as_dict(self) -> dict:
        return {
            "template_id": self.template_id,
            "examination": self.examination,
            "modality": self.modality,
            "body_part": self.body_part,
            "contrast": self.contrast,
            "source": self.source,
            "inferred_from": self.inferred_from,
            "confidence": round(self.confidence, 3),
            "needs_confirmation": self.needs_confirmation,
            "reason": self.reason,
            "candidates": [
                {"template_id": c.template_id, "name": c.name,
                 "score": round(c.score, 3), "evidence": c.evidence}
                for c in self.candidates[:4]
            ],
        }


def _from_dicom(dicom: dict) -> tuple[str | None, str | None, str | None, list[str]]:
    """Modality, body part and contrast phase out of a DICOM context.

    StudyDescription is read as well as BodyPartExamined because the latter is
    frequently blank or coarse in practice -- "CHEST" for an HRCT -- while the
    description carries the department's own study name.
    """
    evidence = []
    modality = (dicom.get("modality") or "").strip().upper() or None
    if modality:
        evidence.append(f"DICOM Modality={modality}")

    text = " ".join(str(dicom.get(k) or "") for k in
                    ("study_description", "series_description", "body_part"))

    body_part, hit = taxonomy.detect_body_part(text)
    if body_part:
        evidence.append(f"DICOM {hit}")

    contrast, chit = taxonomy.detect_contrast(text)
    if contrast:
        evidence.append(f"DICOM {chit}")

    # DX is left as DX. Both it and CR are plain radiography and the mined
    # templates merge them, but the department has authored a separate format
    # for each -- collapsing here would file a DX study under the CR format and
    # the doctor would never see why. `_score` does the merging instead, and
    # only for the mined templates that genuinely have no DX of their own.
    return modality, body_part, contrast, evidence


def _from_text(transcript: str) -> tuple[str | None, str | None, str | None, list[str]]:
    """Modality, body part and contrast phase out of what the doctor said.

    Only the opening of the dictation is searched for the examination. A
    radiologist names the study first -- "HRCT chest shows..." -- and later
    mentions of another modality are usually references to prior imaging
    ("compared with the previous ultrasound"), which must not redirect the
    report.
    """
    evidence = []
    opening = transcript[:280]

    modality, hit = taxonomy.detect_modality(opening)
    if modality:
        evidence.append(f'dictated "{hit}"')
    else:
        modality, hit = taxonomy.detect_modality(transcript)
        if modality:
            evidence.append(f'dictated "{hit}" (later in the dictation)')

    body_part, bhit = taxonomy.detect_body_part(opening)
    if body_part:
        evidence.append(f'dictated "{bhit}"')
    else:
        body_part, bhit = taxonomy.detect_body_part(transcript)
        if body_part:
            evidence.append(f'dictated "{bhit}" (later in the dictation)')

    contrast, chit = taxonomy.detect_contrast(transcript[:400])
    if contrast:
        evidence.append(f'dictated "{chit}"')

    return modality, body_part, contrast, evidence


def _score(modality: str | None, body_part: str | None, source: str) -> list[Candidate]:
    """Rank templates against a detected modality/body part.

    Scoring is intentionally blunt and readable rather than learned. Modality
    carries more weight than body part because getting it wrong changes the
    whole report structure, while a neighbouring body part usually shares one.
    """
    # Inference from the archive sits below a doctor naming the study out loud:
    # "resembles the report we wrote for subdural haemorrhage" is real evidence
    # about which scan this is, and weaker evidence than "MRI brain shows".
    weight = {"requested": 1.0, "dicom": 1.0, "viewer": 0.9,
              "dictation": 0.75, "corpus": 0.6}.get(source, 0.5)

    # The mined templates were derived with DX filed under CR, so a DX study
    # scores against the CR ones. An authored DX format, where one exists, is
    # chosen before this runs and never reaches here.
    mined_modality = "CR" if modality == "DX" else modality

    candidates = []
    for template in registry.templates().values():
        score = 0.0
        evidence = []
        if mined_modality and template["modality"] == mined_modality:
            score += 0.6
            evidence.append(f"modality {modality}")  # as detected, not as merged
        elif mined_modality:
            continue        # wrong modality is disqualifying, not merely worse
        if body_part and template["body_part"] == body_part:
            score += 0.4
            evidence.append(f"body part {body_part}")
        if score == 0:
            continue
        # A template backed by more of the department's own reports is a safer
        # default among equals, but only as a tie-break.
        score += min(template.get("exemplar_count", 0), 40) / 40 * 0.02
        candidates.append(Candidate(
            template_id=template["template_id"],
            name=template["name"],
            # Clamped because the score is shown to a doctor as a confidence.
            # A weighted sum that can reach 1.02 is a scoring detail; "102%
            # confident" is a statement no part of this pipeline should make.
            score=round(min(score * weight, 1.0), 4),
            evidence=evidence,
        ))

    candidates.sort(key=lambda c: -c.score)
    return candidates


def detect(transcript: str, dicom: dict | None = None,
           forced_modality: str | None = None) -> Detection:
    """Identify the examination from the strongest context available.

    `forced_modality` is the doctor naming the format out loud -- "refer the CT
    format". It outranks everything, including the DICOM header, because it is
    the one source that is not an inference: the header says what the scanner
    recorded, and this says what the radiologist wants the report filed as.
    """
    modality = body_part = contrast = None
    evidence: list[str] = []
    source = "none"

    if forced_modality:
        modality = forced_modality
        source = "requested"
        evidence.append(f"you asked for the {forced_modality} format")

    if dicom:
        dicom_modality, body_part, contrast, dicom_evidence = _from_dicom(dicom)
        evidence += dicom_evidence
        if modality is None and dicom_modality:
            modality, source = dicom_modality, "dicom"

    # The dictation fills gaps the DICOM header left. Where the two disagree
    # outright, the dictation wins and the disagreement is reported.
    #
    # It used to only be reported. A worklist open on a CT chest and a doctor
    # dictating "MRI of the right shoulder" produced the string "MRI Chest",
    # a report built in the CT format, and not one MR format among the
    # candidates offered -- so the doctor could not even correct it from the
    # dropdown. Every sentence about technique was dropped on the way, because
    # a CT template has nowhere to put "T1, T2 and PD fat saturated images".
    #
    # The header describes the study the worklist has open. The dictation
    # describes the images the radiologist is looking at. When those are not
    # the same study, the words are the ones about this report -- so the header
    # is set aside, along with the body part and contrast that came with it,
    # and the examination is worked out from the dictation as it would be with
    # no header at all.
    #
    # It stays flagged. A conflict almost always means the wrong patient is
    # selected, which is a worse error than a wrong format and is the one the
    # doctor has to resolve; `needs_confirmation` is set from `conflict` below
    # and the patient block above the report carries the name.
    t_modality, t_body, t_contrast, t_evidence = _from_text(transcript)
    conflict = None
    if t_modality and modality and t_modality != modality:
        conflict = (f"DICOM says {taxonomy.MODALITY_NAMES.get(modality, modality)} but the "
                    f"dictation says {taxonomy.MODALITY_NAMES.get(t_modality, t_modality)}"
                    f" -- check the right patient is selected")
        if source != "requested":
            # Not when the doctor named the format out loud: that is an
            # instruction about how to file this report, and it outranks both.
            modality, source = t_modality, "dictation"
            body_part, contrast = t_body, t_contrast
            evidence = [e for e in evidence if not e.startswith("DICOM")]

    if modality is None and t_modality:
        modality, source = t_modality, "dictation"
        evidence += t_evidence
    if body_part is None and t_body:
        body_part = t_body
        if source == "none":
            source = "dictation"
        evidence += [e for e in t_evidence if "dictated" in e]
    if source == "dictation":
        # Deduplicated at the end of detect(), so adding these twice is safe.
        evidence += t_evidence
    contrast = contrast or t_contrast

    # Nothing named the examination. Ask the archive instead: a dictation that
    # describes a disease matches the report this department wrote for that
    # disease, and that report knows which scan it was.
    inferred_from = None
    inferred_fields: list[str] = []
    if modality is None or body_part is None:
        matches = registry.closest_report(transcript, limit=4)
        if matches:
            _, exemplar = matches[0]
            template = registry.get(exemplar.get("template_id", ""))
            if template:
                if modality is None:
                    modality = template["modality"]
                    inferred_fields.append("modality")
                if body_part is None:
                    body_part = template["body_part"]
                    inferred_fields.append("body part")
                if inferred_fields:
                    inferred_from = exemplar.get("source")
                    source = "corpus" if source == "none" else source
                    # Named with the field it supplied. A dictation whose body
                    # part came from its vertebral levels and whose modality
                    # came from a filed report should not be reported as
                    # "recognised from" a report for a different body part.
                    evidence.append(f"{' and '.join(inferred_fields)} from {inferred_from}")

    candidates = _score(modality, body_part, source)
    # Deduplicated with order preserved: the same phrase can be picked up as
    # evidence for the modality and again for the body part, and a doctor
    # reading why a format was chosen should see each reason once.
    seen: set[str] = set()
    shared = [e for e in evidence if not (e in seen or seen.add(e))]
    for candidate in candidates[:4]:
        candidate.evidence = shared + candidate.evidence

    prefix, _ = taxonomy.detect_exam_prefix(transcript[:280])
    examination = taxonomy.examination_name(modality, body_part, prefix)

    needs_confirmation, reason = _confirmation(candidates, modality, body_part, conflict)

    # An examination worked out from what the disease resembles is always
    # confirmed, however clear the match looked. The doctor never said which
    # scan this was, and the whole report is filed under the answer.
    if inferred_from and not needs_confirmation:
        needs_confirmation = True
        reason = (f"The {' and '.join(inferred_fields)} was not stated. It was taken from "
                  f"{inferred_from} in the report library, so {examination} was assumed — "
                  f"confirm or change it.")

    detection = Detection(
        candidates=candidates,
        modality=modality,
        body_part=body_part,
        contrast=contrast,
        examination=examination,
        source=source,
        needs_confirmation=needs_confirmation,
        reason=reason,
        inferred_from=inferred_from,
    )
    log.info("context: %s (source=%s, confidence=%.2f, confirm=%s)",
             examination, source, detection.confidence, needs_confirmation)
    return detection


def _confirmation(candidates: list[Candidate], modality, body_part, conflict) -> tuple[bool, str | None]:
    """Decide whether to ask the doctor, and say why in words they can act on."""
    if conflict:
        return True, conflict
    if not candidates:
        return True, "No report template matched this examination."
    if modality is None:
        return True, "The examination type could not be identified from the scan or the dictation."
    if body_part is None:
        return True, "The body part could not be identified from the scan or the dictation."
    if candidates[0].score < CONFIDENT_FLOOR:
        return True, f"Low confidence in the report format ({candidates[0].name})."
    if len(candidates) > 1 and candidates[0].score - candidates[1].score < CONFIDENT_MARGIN:
        return True, (f"More than one report format fits: {candidates[0].name} or "
                      f"{candidates[1].name}.")
    return False, None
