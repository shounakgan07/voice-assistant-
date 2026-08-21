"""The radiology pipeline, end to end: transcript in, draft report out.

This is the only module the desktop app needs to know about. Everything the
specification asks for between the corrected transcript and the doctor's review
happens behind `generate`:

    corrected transcript + study context
        -> context.detect        which examination is this
        -> registry              the department's template for it
        -> report_builder        sort the dictation into its sections
        -> validate              numbers, sides, levels, negation, provenance
        -> Draft                 sections, flags, traceability, and a verdict

The verdict is the point. `Draft.needs_review` is what the caller acts on, and
it is true whenever anything at all was uncertain: the examination was
ambiguous, a required section came back empty, a guard fired, or no template
matched. The pipeline never decides that something questionable is fine.

`generate` raises nothing for a missing LLM. It returns a Draft with
`ok=False` and a reason, because the desktop app's fallback is to insert the
plain corrected transcript -- the behaviour it had before any of this existed --
and an exception at this point would lose the dictation instead.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from . import context as context_module
from . import dicom_context, registry, report_builder
from .parse import format_report

log = logging.getLogger(__name__)


@dataclass
class Draft:
    ok: bool
    reason: str | None = None
    transcript: str = ""
    # What the doctor actually said, when the transcript is a translation of it.
    # Carried the whole way to the review window: an English report built from
    # translated speech is two model outputs deep, and the only thing that makes
    # a mistranslation catchable is the doctor seeing their own words beside it.
    spoken: str | None = None
    spoken_language: str | None = None
    study: dict = field(default_factory=dict)
    # Who this report is about, straight from the scan header. Rendered above
    # the first section and written into every saved file, and never editable:
    # it is the record, not something that was dictated.
    header: str = ""
    detection: dict = field(default_factory=dict)
    template_id: str | None = None
    template_name: str | None = None
    sections: dict = field(default_factory=dict)
    # What the doctor dictated, before the department's standard lines were
    # added, and which lines those were. The review window colours the second
    # against the first: a templated assertion the doctor cannot tell from
    # their own words is one they cannot check.
    dictated_sections: dict = field(default_factory=dict)
    templated_lines: dict = field(default_factory=dict)
    exemplar_source: str | None = None
    exemplar_choices: list = field(default_factory=list)
    section_order: list = field(default_factory=list)
    section_titles: dict = field(default_factory=dict)
    validation: dict = field(default_factory=dict)
    flagged_sections: list = field(default_factory=list)
    missing_required: list = field(default_factory=list)
    trace: dict = field(default_factory=dict)
    elapsed_s: float = 0.0

    @property
    def needs_review(self) -> bool:
        """Whether the doctor must look before this is inserted.

        Any single doubt is enough. The alternative -- weighing several small
        doubts and deciding they add up to acceptable -- is a judgement this
        code is not entitled to make on a clinical document.
        """
        return bool(
            not self.ok
            or self.detection.get("needs_confirmation")
            or self.flagged_sections
            or self.missing_required
        )

    @property
    def review_reasons(self) -> list[str]:
        """Why review is needed, in the doctor's terms.

        Deduplicated with order preserved. A failure to match a template shows
        up as both the draft's reason and the detection's, and telling a doctor
        the same thing twice makes the list look longer than the problem is.
        """
        reasons = []
        if not self.ok and self.reason:
            reasons.append(self.reason)
        if self.detection.get("needs_confirmation") and self.detection.get("reason"):
            reasons.append(self.detection["reason"])
        if self.missing_required:
            reasons.append("Nothing was dictated for: " + ", ".join(self.missing_required))
        for finding in self.validation.get("findings", []):
            reasons.append(finding["detail"])

        seen: set[str] = set()
        return [r for r in reasons if not (r in seen or seen.add(r))]

    def text(self) -> str:
        """The report as the department lays it out, ready for insertion.

        The patient block goes on top, because this string is a whole report
        and a report without a patient on it is not one.
        """
        body = format_report(self.sections, self.section_order, self.section_titles)
        head = (self.header or "").strip()
        if not body.strip():
            return body
        return f"{head}{chr(10)}{chr(10)}{body}" if head else body

    def as_dict(self) -> dict:
        return {
            "ok": self.ok,
            "reason": self.reason,
            "template_id": self.template_id,
            "template_name": self.template_name,
            "spoken": self.spoken,
            "spoken_language": self.spoken_language,
            "sections": self.sections,
            "dictated_sections": self.dictated_sections,
            "templated_lines": self.templated_lines,
            "exemplar_source": self.exemplar_source,
            "exemplar_choices": self.exemplar_choices,
            "section_order": self.section_order,
            "section_titles": self.section_titles,
            "detection": self.detection,
            "study": self.study,
            "header": self.header,
            # Saved so a draft reopened from history can still answer "did I
            # say that?" -- without it the trace offsets point into nothing.
            "transcript": self.transcript,
            "validation": self.validation,
            "flagged_sections": self.flagged_sections,
            "missing_required": self.missing_required,
            "needs_review": self.needs_review,
            "review_reasons": self.review_reasons,
            "trace": self.trace,
            "elapsed_s": self.elapsed_s,
        }


def generate(transcript: str, study: dict | None = None,
             template_id: str | None = None,
             exemplar_source: str | None = None,
             spoken: str | None = None,
             spoken_language: str | None = None,
             forced_modality: str | None = None) -> Draft:
    """Produce a draft report from a corrected transcript.

    `study` is a DICOM context if one is available; when it is None the
    configured provider is asked for one, and the dictation alone is used if
    there is none. `template_id` overrides detection, which is how the review
    window re-runs generation after the doctor picks a different format.
    """
    transcript = (transcript or "").strip()
    if not transcript:
        return Draft(ok=False, reason="Nothing was dictated.",
                     spoken=spoken, spoken_language=spoken_language)

    if study is None:
        study = dicom_context.get_provider().current().as_dict()

    detection = context_module.detect(transcript, study if study else None,
                                      forced_modality=forced_modality)

    # Which format, in order of authority:
    #
    #   1. the doctor picked one in the review window
    #   2. the department authored one for this modality
    #   3. the template mined from what they have already filed
    #
    # The authored format applies however the modality was established -- said
    # out loud, read off the scan header, or inferred from the words. A
    # department that has written down how its CT reports look has answered the
    # question for every CT report, not only the ones where somebody remembered
    # to say so.
    template = None
    if not template_id and detection.modality:
        template = registry.authored_for(detection.modality)
        if template:
            log.info("using the authored %s format (modality from %s)",
                     detection.modality, detection.source)

    if template is None:
        chosen = template_id or detection.template_id
        template = registry.get(chosen) if chosen else None

    if template is None:
        detail = detection.as_dict()
        detail["needs_confirmation"] = True
        detail["reason"] = detail.get("reason") or "No report template matched this examination."
        return Draft(
            ok=False,
            reason=detail["reason"],
            transcript=transcript,
            spoken=spoken,
            spoken_language=spoken_language,
            study=study,
            detection=detail,
        )

    detection_dict = detection.as_dict()
    # Every format, so the review window can offer the full list when the
    # detected one is wrong. Detection ranks candidates; the doctor is not
    # limited to them.
    detection_dict["all_templates"] = registry.choices()
    if template_id and template_id != detection.template_id:
        # The doctor overrode the detected format. Recorded, because the draft
        # then no longer matches what detection concluded and the audit trail
        # should say who chose.
        detection_dict["overridden_to"] = template_id
        detection_dict["needs_confirmation"] = False

    try:
        built = report_builder.build_report(transcript, template, detection_dict,
                                            exemplar_source=exemplar_source,
                                            study=study)
    except report_builder.ReportUnavailable as exc:
        log.warning("report generation unavailable: %s", exc)
        return Draft(
            ok=False,
            reason=f"The report model is unavailable ({exc}).",
            transcript=transcript,
            spoken=spoken,
            spoken_language=spoken_language,
            study=study,
            detection=detection_dict,
            template_id=template["template_id"],
            template_name=template["name"],
        )
    except (ValueError, KeyError) as exc:
        log.exception("report generation failed")
        return Draft(
            ok=False,
            reason=f"The report could not be generated ({exc}).",
            transcript=transcript,
            spoken=spoken,
            spoken_language=spoken_language,
            study=study,
            detection=detection_dict,
            template_id=template["template_id"],
            template_name=template["name"],
        )

    draft = Draft(
        ok=True,
        transcript=transcript,
        spoken=spoken,
        spoken_language=spoken_language,
        study=study,
        header=report_builder.patient_header(study),
        detection=detection_dict,
        template_id=built["template_id"],
        template_name=built["template_name"],
        sections=built["sections"],
        dictated_sections=built["dictated_sections"],
        templated_lines=built["templated_lines"],
        exemplar_source=built["exemplar_source"],
        exemplar_choices=built["exemplar_choices"],
        section_order=built["section_order"],
        section_titles=built["section_titles"],
        validation=built["validation"],
        flagged_sections=built["flagged_sections"],
        missing_required=built["missing_required"],
        trace=built["trace"],
        elapsed_s=built["elapsed_s"],
    )
    log.info("draft: %s, review=%s (%s)", draft.template_id, draft.needs_review,
             "; ".join(draft.review_reasons[:2]) or "no concerns")
    return draft


def health() -> dict:
    return {
        "context_provider": dicom_context.get_provider().name,
        **report_builder.health(),
    }
