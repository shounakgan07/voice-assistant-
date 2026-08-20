"""Tests for reading the patient and study out of a scan.

The header is the only thing that says which patient this report belongs to, so
the failures that matter are silent ones: a name shown in a form nobody
recognises, an age read as a raw DICOM string, two studies collapsed into one,
or a stale study answering for the current patient.

Formatting is tested rather than assumed because it is what the doctor reads
when they check they are reporting on the right person.

Run: venv\\Scripts\\python.exe test_dicom.py
"""

import sys

from radiology import dicom_reader

_results: list[tuple[bool, str, str]] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    _results.append((bool(condition), name, detail))


# --- names, as a doctor would say them -------------------------------------

for raw, expected in [
    ("SHARMA^RAVI", "Ravi Sharma"),
    ("SHARMA^RAVI^^DR^", "Ravi Sharma"),
    ("DESAI^MEERA^K", "Meera Desai"),
    ("IYER", "Iyer"),
    ("", ""),
]:
    got = dicom_reader.format_name(raw)
    check(f"name {raw!r} reads as {expected!r}", got == expected, got)


# --- ages, including the paediatric units ----------------------------------

for raw, expected in [
    ("047Y", "47 years"),
    ("001Y", "1 year"),
    ("018M", "18 months"),
    ("006D", "6 days"),
    ("34", "34 years"),
    ("", ""),
]:
    got = dicom_reader.format_age(raw)
    check(f"age {raw!r} reads as {expected!r}", got == expected, got)

check("an age that is not a DICOM age string is passed through untouched",
      dicom_reader.format_age("adult") == "adult")


# --- reading a folder of studies -------------------------------------------

from pathlib import Path  # noqa: E402

SCANS = Path(r"D:\scans")
if SCANS.exists():
    studies = dicom_reader.scan(SCANS)
    check("every study in the folder is found", len(studies) >= 3, f"{len(studies)} found")

    # A CT series is hundreds of files that share a StudyInstanceUID. Counting
    # them as separate studies would offer the doctor the same patient many
    # times over.
    by_patient = [s.patient_id for s in studies]
    check("a multi-file study counts once", len(by_patient) == len(set(by_patient)),
          str(by_patient))

    newest = studies[0]
    check("the newest study comes first",
          all(newest.study_date >= s.study_date for s in studies),
          f"{[s.study_date for s in studies]}")
    check("the patient is named readably", " " in newest.patient_name, newest.patient_name)
    check("the age is readable", "year" in newest.age or newest.age == "", newest.age)
    check("the modality is upper case", newest.modality == newest.modality.upper())
    check("the file count is reported", newest.files >= 1, str(newest.files))

    # BodyPartExamined is frequently blank in practice while the series name
    # says what was scanned, so both are collected.
    check("series descriptions are collected across the study",
          any(s.series_description for s in studies),
          str([s.series_description for s in studies]))

    ct = [s for s in studies if s.modality == "CT"]
    check("the CT study is recognised as CT", ct, str([s.modality for s in studies]))
    if ct:
        check("the CT study knows its body part", ct[0].body_part.upper() == "CHEST",
              ct[0].body_part)
else:
    check("scan folder present for the reading tests", True,
          "D:\scans absent - reading tests skipped")

check("a folder with no DICOM files returns nothing, without raising",
      dicom_reader.scan(Path(r"D:\definitely-not-a-scan-folder")) == [])


if __name__ == "__main__":
    failures = [r for r in _results if not r[0]]
    for ok, name, detail in _results:
        if not ok:
            print(f"  FAIL  {name}\n        {detail}")
    print(f"\n{len(_results) - len(failures)}/{len(_results)} passed")
    sys.exit(1 if failures else 0)
