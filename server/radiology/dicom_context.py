"""Where the patient and study context comes from.

The specification is explicit that this must not be faked, and it is right to
be. A pipeline that quietly invents a patient context is one that will one day
attach a report to the wrong study, and it will do it without anything looking
broken. So this module is an interface with three honest implementations and no
pretending:

  NoContext          there is no integration. Returns nothing, and the
                     examination is detected from the dictation alone.
  MockContext        a fixed study, from JSON, for development and the tests.
  FileContext        a context file a viewer rewrites per study. A file rather
                     than a socket because every PACS viewer can be made to
                     write one and few can be made to call an API.
  ScanFolderContext  the scans themselves. Reads the newest study's header out
                     of a folder the scanner or PACS writes into, which needs
                     nothing from any other system.
  WorklistContext    a typed list of patients, for testing before any scan
                     exists. Same fields, so the pipeline behind it cannot tell
                     the two apart.

The fields are DICOM's own, so a real integration fills them from the header
with no translation: PatientID, StudyInstanceUID, AccessionNumber, Modality,
BodyPartExamined, StudyDescription, SeriesDescription. The department's own
report header -- seen in the filed reports -- asks for Patient ID, Name, Age,
Sex, Accession Number, Modality, Referring Physician and Study Date, which is
the same set.

No pixel data is ever read. `dicom_reader` stops at the end of the header,
which is where every field above lives, so a 300 MB series costs the same to
open as a 300 KB one.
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
        """A one-line description for the review window.

        Patient first, because that is what the doctor checks they are
        reporting on before they read a word of the findings.
        """
        who = " ".join(b for b in (self.patient_name, _bracket(self.age, self.sex)) if b)
        bits = [b for b in (who, self.patient_id,
                            self.study_description or self.modality) if b]
        return "  \u00b7  ".join(bits) if bits else "no study context"


def _bracket(age: str, sex: str) -> str:
    inner = " / ".join(b for b in (age, {"M": "Male", "F": "Female"}.get(sex, sex)) if b)
    return f"({inner})" if inner else ""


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


class ScanFolderContext(ContextProvider):
    """Reads the newest study from a folder the scanner or PACS writes into.

    The real integration, and the one that needs nothing from anybody else: no
    viewer plugin, no API, no file written by hand. Point it at wherever scans
    land and the header answers who the patient is and what was scanned.

    Rescanned on each dictation rather than cached, because the doctor moves on
    to the next patient and a cached study would file the next report against
    the last one.
    """

    name = "dicom"

    def __init__(self, folder: Path):
        self.folder = Path(folder)
        if not self.folder.exists():
            log.warning("scan folder does not exist yet: %s", self.folder)

    def current(self) -> StudyContext:
        from . import dicom_reader

        study = dicom_reader.newest(self.folder)
        if study is None:
            return StudyContext(source="dicom:empty")

        data = study.as_dict()
        known = {f for f in StudyContext.__dataclass_fields__ if f not in ("extra", "source")}
        fields = {k: v for k, v in data.items() if k in known}
        extra = {k: v for k, v in data.items() if k not in known and k != "source"}
        extra["files"] = study.files
        extra["path"] = study.path
        log.info("study: %s / %s / %s %s",
                 study.patient_id or "no id", study.patient_name or "no name",
                 study.modality, study.body_part or study.study_description)
        return StudyContext(source="dicom", extra=extra, **fields)


class WorklistContext(ContextProvider):
    """The patient to report on, taken from a typed list.

    For testing before the scans arrive. Produces exactly the fields
    `ScanFolderContext` produces, so the pipeline behind it cannot tell which
    one it is talking to and nothing has to change on the day it switches.

    Which patient is chosen comes from `RADIOLOGY_PATIENT` -- an id or part of
    a name -- and without it the newest study wins, the same rule the scans
    follow. Re-read on every dictation, so changing the setting takes effect on
    the next one rather than at the next restart.
    """

    name = "worklist"

    def __init__(self, path: Path):
        self.path = Path(path)

    def current(self) -> StudyContext:
        from . import worklist

        patients = worklist.load(self.path)
        if not patients:
            return StudyContext(source="worklist:empty")

        wanted = (os.getenv("RADIOLOGY_PATIENT") or "").strip() or None
        patient = worklist.select(patients, wanted)
        if patient is None:
            return StudyContext(source="worklist:empty")

        known = {f for f in StudyContext.__dataclass_fields__ if f not in ("extra", "source")}
        fields = {k: str(v) for k, v in patient.items() if k in known}
        extra = {k: v for k, v in patient.items() if k not in known and k != "source"}
        extra["worklist_size"] = len(patients)
        log.info("worklist patient: %s / %s / %s %s",
                 fields.get("patient_id", "no id"), fields.get("patient_name", "no name"),
                 fields.get("modality", "?"), fields.get("body_part", ""))
        return StudyContext(source="worklist", extra=extra, **fields)


def get_provider() -> ContextProvider:
    """Choose a provider from the environment.

        RADIOLOGY_CONTEXT=none                    (default)
        RADIOLOGY_CONTEXT=dicom:D:\\scans          a folder scans arrive in
        RADIOLOGY_CONTEXT=worklist:file\\format\\patient_data.docx
                                                  a typed list, for testing;
                                                  RADIOLOGY_PATIENT picks one
        RADIOLOGY_CONTEXT=file:C:\\path\\study.json
        RADIOLOGY_CONTEXT=mock:{"modality": "CT", "study_description": "HRCT CHEST"}
    """
    setting = (os.getenv("RADIOLOGY_CONTEXT") or "none").strip()
    if setting.startswith("dicom:"):
        return ScanFolderContext(Path(setting[6:].strip()))
    if setting.startswith("worklist:"):
        return WorklistContext(Path(setting[9:].strip()))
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
