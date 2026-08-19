"""Where the patient and study context comes from.

The specification is explicit that this must not be faked, and it is right to
be. A pipeline that quietly invents a patient context is one that will one day
attach a report to the wrong study, and it will do it without anything looking
broken. So this module is an interface with three honest implementations and no
pretending:

  NoContext      there is no viewer integration. Returns nothing, and the
                 examination is detected from the dictation alone.
  MockContext    a fixed study, from JSON, for development and the tests.
  FileContext    reads a context file that a viewer writes. This is the one
                 real integration point, and it is a file rather than a socket
                 because every PACS viewer can be made to write a file and few
                 of them can be made to call an API.

The fields are DICOM's own, so a real integration fills them from the header
with no translation: PatientID, StudyInstanceUID, AccessionNumber, Modality,
BodyPartExamined, StudyDescription, SeriesDescription. The department's own
report header -- seen in the filed reports -- asks for Patient ID, Name, Age,
Sex, Accession Number, Modality, Referring Physician and Study Date, which is
the same set.

Nothing here reads a DICOM file. Parsing pixel data is a different job with a
different dependency, and the report pipeline only ever needs the header
fields, which a viewer already has.
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

# How stale a viewer-written context may be before it is ignored. A doctor who
# closed the viewer an hour ago and started dictating into Word must not have
# that report filed against the last study they happened to look at.
MAX_AGE_S = 900


@dataclass
class StudyContext:
    patient_id: str = ""
    patient_name: str = ""
    age: str = ""
    sex: str = ""
    accession_number: str = ""
    study_uid: str = ""
    study_id: str = ""
    modality: str = ""
    body_part: str = ""
    study_description: str = ""
    series_description: str = ""
    referring_physician: str = ""
    study_date: str = ""
    source: str = "none"
    extra: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return asdict(self)

    def is_empty(self) -> bool:
        return not any((self.modality, self.body_part, self.study_description,
                        self.series_description, self.study_uid, self.accession_number))

    def label(self) -> str:
        """A one-line description for the review window."""
        bits = [b for b in (self.patient_id, self.study_description or self.modality) if b]
        return " / ".join(bits) if bits else "no study context"


class ContextProvider:
    name = "base"

    def current(self) -> StudyContext:
        raise NotImplementedError


class NoContext(ContextProvider):
    """No viewer integration. The dictation is the only evidence."""

    name = "none"

    def current(self) -> StudyContext:
        return StudyContext(source="none")


class MockContext(ContextProvider):
    """A fixed study, for development and tests.

    Deliberately loud in the log. A mock patient context that was left switched
    on by accident is exactly the failure this module refuses to be silent
    about.
    """

    name = "mock"

    def __init__(self, data: dict):
        self._data = data
        log.warning("USING MOCK DICOM CONTEXT: %s -- not for clinical use",
                    data.get("study_description") or data.get("modality"))

    def current(self) -> StudyContext:
        known = {f for f in StudyContext.__dataclass_fields__ if f not in ("extra", "source")}
        fields = {k: str(v) for k, v in self._data.items() if k in known}
        extra = {k: v for k, v in self._data.items() if k not in known}
        return StudyContext(source="mock", extra=extra, **fields)


class FileContext(ContextProvider):
    """Reads a JSON context file written by the DICOM viewer.

    The integration contract is one file, rewritten whenever the doctor opens a
    study. Age is checked rather than assumed current, because a file that
    stopped being updated looks identical to one that is up to date.
    """

    name = "file"

    def __init__(self, path: Path, max_age_s: int = MAX_AGE_S):
        self.path = Path(path)
        self.max_age_s = max_age_s

    def current(self) -> StudyContext:
        try:
            stat = self.path.stat()
        except OSError:
            return StudyContext(source="file:absent")

        age = time.time() - stat.st_mtime
        if age > self.max_age_s:
            log.info("study context is %.0f minutes old; ignoring it", age / 60)
            return StudyContext(source="file:stale")

        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            log.warning("could not read study context %s: %s", self.path, exc)
            return StudyContext(source="file:unreadable")

        known = {f for f in StudyContext.__dataclass_fields__ if f not in ("extra", "source")}
        # DICOM keyword spellings accepted alongside the snake_case ones, so a
        # viewer can write the header out as it already has it.
        aliases = {
            "PatientID": "patient_id", "PatientName": "patient_name",
            "PatientAge": "age", "PatientSex": "sex",
            "AccessionNumber": "accession_number", "StudyInstanceUID": "study_uid",
            "StudyID": "study_id", "Modality": "modality",
            "BodyPartExamined": "body_part", "StudyDescription": "study_description",
            "SeriesDescription": "series_description",
            "ReferringPhysicianName": "referring_physician", "StudyDate": "study_date",
        }
        fields, extra = {}, {}
        for key, value in data.items():
            target = aliases.get(key, key)
            if target in known:
                fields[target] = str(value)
            else:
                extra[key] = value
        return StudyContext(source="file", extra=extra, **fields)


def get_provider() -> ContextProvider:
    """Choose a provider from the environment.

        RADIOLOGY_CONTEXT=none                    (default)
        RADIOLOGY_CONTEXT=file:C:\\path\\study.json
        RADIOLOGY_CONTEXT=mock:{"modality": "CT", "study_description": "HRCT CHEST"}
    """
    setting = (os.getenv("RADIOLOGY_CONTEXT") or "none").strip()
    if setting.startswith("file:"):
        return FileContext(Path(setting[5:].strip()))
    if setting.startswith("mock:"):
        try:
            return MockContext(json.loads(setting[5:].strip()))
        except json.JSONDecodeError as exc:
            log.error("RADIOLOGY_CONTEXT mock is not valid JSON (%s); using none", exc)
            return NoContext()
    return NoContext()


# A study that exercises the whole pipeline, matching the specification's own
# example. Used by the tests and available as a ready-made mock setting.
SAMPLE = {
    "patient_id": "TEST-001",
    "study_id": "STUDY-001",
    "accession_number": "ACC-001",
    "modality": "CT",
    "body_part": "CHEST",
    "study_description": "HRCT CHEST",
}
