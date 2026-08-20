"""Reads the patient and study from the scan the radiologist is looking at.

Nothing here opens pixel data. A DICOM file is a header followed by an image,
the header is at the front, and every field this pipeline needs -- who the
patient is, which scanner, which body part -- is in it. `stop_before_pixels`
means a 300 MB series costs the same to read as a 300 KB one.

The doctor is not asked which study they are reporting. They are looking at the
newest one that arrived, so that is the one this reports on, and the choice is
shown in the review window rather than assumed silently. A radiologist working
through a backlog can point the app at a single study folder instead.

Two things are deliberately careful.

**One study, not one file.** A CT series is hundreds of files that share a
StudyInstanceUID, and reading them all to answer one question would take
seconds. Files are grouped by study and one representative header is read per
study -- but every *series* description in that study is collected, because
BodyPartExamined is frequently blank while "HRCT CHEST" sits in the series
description right beside it.

**A patient name is not a search key.** DICOM names arrive as
`SHARMA^RAVI^^DR^` and are shown to the doctor as "Ravi Sharma". They are never
used to match anything, and never leave the machine.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

# Extensions worth opening. DICOM files frequently have no extension at all,
# which is why a bare file is tried too -- the magic number decides.
_SUFFIXES = {".dcm", ".dic", ".dicom", ".ima", ""}

# How many files to look at before giving up. A study folder holds hundreds of
# slices and they all carry the same header; a scan of the whole disk is not
# what this is for.
MAX_FILES = 4000


@dataclass
class Study:
    """One study, as the header describes it."""

    study_uid: str = ""
    patient_id: str = ""
    patient_name: str = ""
    age: str = ""
    sex: str = ""
    accession_number: str = ""
    modality: str = ""
    body_part: str = ""
    study_description: str = ""
    series_description: str = ""
    referring_physician: str = ""
    study_date: str = ""
    path: str = ""
    files: int = 0

    def as_dict(self) -> dict:
        return {
            "patient_id": self.patient_id,
            "patient_name": self.patient_name,
            "age": self.age,
            "sex": self.sex,
            "accession_number": self.accession_number,
            "study_uid": self.study_uid,
            "modality": self.modality,
            "body_part": self.body_part,
            "study_description": self.study_description,
            "series_description": self.series_description,
            "referring_physician": self.referring_physician,
            "study_date": self.study_date,
            "source": "dicom",
        }


def _is_dicom(path: Path) -> bool:
    """DICM at byte 128, which is what makes a DICOM file one.

    Cheaper and more reliable than the extension: the files a PACS writes are
    routinely called `IM000001` with no suffix at all.
    """
    try:
        with path.open("rb") as fh:
            fh.seek(128)
            return fh.read(4) == b"DICM"
    except OSError:
        return False


def format_name(raw: str) -> str:
    """`SHARMA^RAVI^^DR^` -> `Ravi Sharma`.

    DICOM orders a name family-first and pads it with carets. Shown to the
    doctor the way they would say it, and only ever shown -- nothing matches on
    a patient name.
    """
    parts = [p.strip() for p in str(raw or "").split("^") if p.strip()]
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0].title()
    family, given = parts[0], parts[1]
    return f"{given.title()} {family.title()}"


def format_age(raw: str) -> str:
    """`047Y` -> `47 years`. Months and days are kept as such, for paediatrics."""
    text = str(raw or "").strip()
    match = re.fullmatch(r"0*(\d+)\s*([DWMY])?", text, re.I)
    if not match:
        return text
    value = match.group(1)
    unit = (match.group(2) or "Y").upper()
    word = {"D": "day", "W": "week", "M": "month", "Y": "year"}[unit]
    return f"{value} {word}" + ("s" if value != "1" else "")


def _read_header(path: Path):
    import pydicom

    return pydicom.dcmread(str(path), stop_before_pixels=True, force=True)


def _get(dataset, name: str) -> str:
    value = getattr(dataset, name, "")
    return str(value).strip() if value is not None else ""


def scan(folder: Path, max_files: int = MAX_FILES) -> list[Study]:
    """Every study under `folder`, newest first.

    Grouped by StudyInstanceUID so a series of four hundred slices counts once.
    """
    try:
        import pydicom  # noqa: F401
    except ImportError:
        log.error("pydicom is not installed; DICOM context is unavailable "
                  "(pip install pydicom)")
        return []

    folder = Path(folder)
    if not folder.exists():
        log.warning("scan folder does not exist: %s", folder)
        return []

    studies: dict[str, Study] = {}
    series_seen: dict[str, set[str]] = {}
    looked_at = 0

    for path in sorted(folder.rglob("*"), key=lambda p: -_mtime(p)):
        if looked_at >= max_files:
            log.info("stopped after %d files", max_files)
            break
        if not path.is_file() or path.suffix.lower() not in _SUFFIXES:
            continue
        if not _is_dicom(path):
            continue
        looked_at += 1

        try:
            header = _read_header(path)
        except Exception as exc:
            log.debug("unreadable DICOM %s: %s", path.name, exc)
            continue

        uid = _get(header, "StudyInstanceUID") or str(path.parent)
        study = studies.get(uid)
        if study is None:
            study = Study(
                study_uid=uid,
                patient_id=_get(header, "PatientID"),
                patient_name=format_name(_get(header, "PatientName")),
                age=format_age(_get(header, "PatientAge")),
                sex=_get(header, "PatientSex"),
                accession_number=_get(header, "AccessionNumber"),
                modality=_get(header, "Modality").upper(),
                body_part=_get(header, "BodyPartExamined"),
                study_description=_get(header, "StudyDescription"),
                referring_physician=format_name(_get(header, "ReferringPhysicianName")),
                study_date=_get(header, "StudyDate"),
                path=str(path.parent),
            )
            studies[uid] = study
            series_seen[uid] = set()

        study.files += 1
        # Series descriptions are collected across the whole study because
        # BodyPartExamined is often blank while the series name says "HRCT
        # CHEST" -- and a study can hold several, which together describe the
        # examination better than any single one.
        description = _get(header, "SeriesDescription")
        if description:
            series_seen[uid].add(description)

    for uid, study in studies.items():
        study.series_description = " / ".join(sorted(series_seen[uid])[:6])

    ordered = sorted(studies.values(), key=lambda s: (s.study_date, s.path), reverse=True)
    if ordered:
        log.info("found %d DICOM stud%s under %s (read %d file(s))",
                 len(ordered), "y" if len(ordered) == 1 else "ies", folder, looked_at)
    else:
        log.info("no DICOM files under %s", folder)
    return ordered


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def newest(folder: Path) -> Study | None:
    """The study the radiologist is most likely to be looking at."""
    found = scan(folder)
    return found[0] if found else None
