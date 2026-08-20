"""The patients to report on, before there is a PACS to ask.

`dicom_reader` reads the scans themselves and is what runs in the hospital.
This reads a list somebody typed -- the department's `patient_data.docx`, or a
JSON or CSV export -- and exists so the whole pipeline can be exercised on
twenty patients across seven modalities without twenty scans to hand.

It is deliberately the same shape as the DICOM path and produces the same
fields, so nothing downstream can tell the difference and nothing has to be
rewritten when the real data arrives. Switching between them is one line of
`server/.env`.

The .docx is read as blocks separated by a patient heading:

    Patient 3 - TEST-003
    Name: Anil Verma
    Age: 60
    Sex: M
    Modality: CT
    Body Part: CHEST
    Study Description: HRCT Chest

Any `Label: value` line becomes a field, so a column the department adds later
arrives without this file changing.
"""

from __future__ import annotations

import csv
import json
import logging
import re
import zipfile
from pathlib import Path

log = logging.getLogger(__name__)

# "Patient 3 - TEST-003", with any dash the word processor produced.
_HEADING = re.compile(r"^\s*patient\s*(\d+)?\s*[-‐-―:]*\s*([A-Za-z0-9_-]+)?\s*$", re.I)
_FIELD = re.compile(r"^\s*([A-Za-z][A-Za-z /_]{1,40}?)\s*[:\-]\s*(.+?)\s*$")

# The department's labels, mapped onto the DICOM field names the rest of the
# pipeline already speaks.
_LABELS = {
    "name": "patient_name",
    "patient name": "patient_name",
    "patient id": "patient_id",
    "id": "patient_id",
    "age": "age",
    "sex": "sex",
    "gender": "sex",
    "study date": "study_date",
    "date": "study_date",
    "modality": "modality",
    "body part": "body_part",
    "bodypart": "body_part",
    "study description": "study_description",
    "description": "study_description",
    "series description": "series_description",
    "referring physician": "referring_physician",
    "referred by": "referring_physician",
    "accession number": "accession_number",
    "accession": "accession_number",
    "template group": "template_group",
}


def _docx_lines(path: Path) -> list[str]:
    with zipfile.ZipFile(path) as archive:
        xml = archive.read("word/document.xml").decode("utf-8", "replace")
    xml = re.sub(r"</w:p>", "\n", xml)
    xml = re.sub(r"<w:tab[^>]*/>", "\t", xml)
    xml = re.sub(r"<[^>]+>", "", xml)
    import html

    return [re.sub(r"[ \t]+", " ", l).strip()
            for l in html.unescape(xml).split("\n") if l.strip()]


def _from_docx(path: Path) -> list[dict]:
    patients: list[dict] = []
    current: dict | None = None

    for line in _docx_lines(path):
        heading = _HEADING.match(line)
        if heading:
            current = {}
            if heading.group(2):
                current["patient_id"] = heading.group(2)
            patients.append(current)
            continue
        if current is None:
            continue                     # the document's own title, before any patient
        field = _FIELD.match(line)
        if not field:
            continue
        label = re.sub(r"\s+", " ", field.group(1)).strip().lower()
        key = _LABELS.get(label)
        if key:
            current[key] = field.group(2).strip()

    # A heading alone is not a patient. The document's own title -- "Patient
    # Data" -- matches the heading pattern and would otherwise arrive as a
    # patient with no fields at all, and then be reported on.
    return [p for p in patients if p.get("patient_name") or p.get("modality")]


def _from_json(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = data.get("patients") or data.get("studies") or [data]
    return [dict(p) for p in data]


def _from_csv(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    out = []
    for row in rows:
        patient = {}
        for label, value in row.items():
            key = _LABELS.get((label or "").strip().lower(), (label or "").strip().lower())
            if value and value.strip():
                patient[key] = value.strip()
        if patient:
            out.append(patient)
    return out


def load(path: Path) -> list[dict]:
    """Every patient in the worklist, in the order the file lists them."""
    path = Path(path)
    if not path.exists():
        log.error("worklist not found: %s", path)
        return []

    try:
        if path.suffix.lower() == ".docx":
            patients = _from_docx(path)
        elif path.suffix.lower() == ".json":
            patients = _from_json(path)
        elif path.suffix.lower() in (".csv", ".tsv"):
            patients = _from_csv(path)
        else:
            log.error("unsupported worklist format: %s", path.suffix)
            return []
    except Exception as exc:
        log.error("could not read the worklist %s: %s", path.name, exc)
        return []

    for patient in patients:
        patient.setdefault("source", "worklist")
        # Ages are typed as bare numbers in a list a person wrote, and read as
        # "047Y" from a scanner. Both are shown the same way.
        age = str(patient.get("age") or "").strip()
        if age.isdigit():
            patient["age"] = f"{age} year" + ("s" if age != "1" else "")

    log.info("worklist: %d patient(s) from %s", len(patients), path.name)
    return patients


def select(patients: list[dict], wanted: str | None) -> dict | None:
    """The patient to report on.

    `wanted` matches a patient id or a name, case-insensitively and on a
    partial name, so "TEST-003", "test-003" and "Anil" all reach the same
    person. Without it the last study by date is used, which is the same rule
    the DICOM reader follows: the newest one is the one on screen.
    """
    if not patients:
        return None

    if wanted:
        needle = wanted.strip().lower()
        for patient in patients:
            if (patient.get("patient_id") or "").lower() == needle:
                return patient
        for patient in patients:
            if needle in (patient.get("patient_name") or "").lower():
                return patient
        log.warning("no patient matching %r in the worklist; using the newest study",
                    wanted)

    return max(patients, key=lambda p: (p.get("study_date") or "", p.get("patient_id") or ""))
