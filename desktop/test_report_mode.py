"""Tests for the report mode switch and the text the review window produces.

No window is opened and no model runs. What these pin down are the two places
where Phase 2 can break something that already worked:

  1. The mode switch. `DESKTOP_MODE=dictation` is the default and must never
     take the radiology path, because everyone using this tool today is on it.
     `auto` must decide on whether a study is actually open rather than on
     anything it reads in the dictation.

  2. The assembled report. Whatever the doctor edited is what gets pasted, and
     a section they emptied must not come back as a bare heading.

Run: venv\\Scripts\\python.exe -m desktop.test_report_mode
"""

import os
import sys

from .app import AUTO, DICTATION, RADIOLOGY, DictationApp
from .report_review import assemble

_results: list[tuple[bool, str, str]] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    _results.append((bool(condition), name, detail))


class ModeOnly(DictationApp):
    """Just the mode decision -- no microphone, tray, overlay or keyboard hook."""

    def __init__(self, mode: str):
        self.mode = mode


def with_context(value: str | None):
    if value:
        os.environ["RADIOLOGY_CONTEXT"] = value
    else:
        os.environ.pop("RADIOLOGY_CONTEXT", None)


# --- the mode switch -------------------------------------------------------

with_context(None)
check("dictation is the default mode", DICTATION == "dictation")
check("dictation mode never builds a report", not ModeOnly(DICTATION)._radiology_wanted())
check("radiology mode always builds a report", ModeOnly(RADIOLOGY)._radiology_wanted())
check("auto with no study open stays in dictation", not ModeOnly(AUTO)._radiology_wanted())

with_context('mock:{"modality": "CT", "study_description": "HRCT CHEST"}')
check("auto with a study open builds a report", ModeOnly(AUTO)._radiology_wanted())
check("dictation mode ignores an open study", not ModeOnly(DICTATION)._radiology_wanted())

# An unreadable context must not take the tool down, and must not silently
# turn report mode on either.
with_context("file:Z:\\does\\not\\exist.json")
check("an absent context file falls back to dictation", not ModeOnly(AUTO)._radiology_wanted())
with_context("mock:{not valid json")
check("a malformed context falls back to dictation", not ModeOnly(AUTO)._radiology_wanted())
with_context(None)


# --- the assembled report --------------------------------------------------

ORDER = ["clinical_profile", "technique", "findings", "impression"]
TITLES = {"clinical_profile": "Clinical Profile", "technique": "Technique",
          "findings": "Findings", "impression": "Impression"}

full = assemble(ORDER, TITLES, {
    "clinical_profile": "H/O cough with expectoration.",
    "technique": "Serial axial sections of the thorax were studied.",
    "findings": "Tree in bud opacities are noted in the right upper lobe.",
    "impression": "Likely tubercular.",
})
check("every section appears, uppercase, in template order",
      full.index("CLINICAL PROFILE:") < full.index("TECHNIQUE:")
      < full.index("FINDINGS:") < full.index("IMPRESSION:"), full)
check("the doctor's text is carried through verbatim",
      "Tree in bud opacities are noted in the right upper lobe." in full, full)

partial = assemble(ORDER, TITLES, {
    "clinical_profile": "",
    "technique": "   ",
    "findings": "Tree in bud opacities.",
    "impression": "Likely tubercular.",
})
check("an empty section is dropped, not left as a bare heading",
      "CLINICAL PROFILE:" not in partial and "TECHNIQUE:" not in partial, partial)
check("the remaining sections survive",
      "FINDINGS:" in partial and "IMPRESSION:" in partial, partial)

edited = assemble(ORDER, TITLES, {"findings": "  Edited by the doctor.  "})
check("surrounding whitespace from the editor is trimmed",
      edited == "FINDINGS:\nEdited by the doctor.", repr(edited))

check("a report with nothing in it assembles to nothing",
      assemble(ORDER, TITLES, {"findings": "", "impression": ""}) == "")

multiline = assemble(["findings"], {"findings": "Findings"},
                     {"findings": "First line.\nSecond line."})
check("paragraphs inside a section are preserved",
      multiline == "FINDINGS:\nFirst line.\nSecond line.", repr(multiline))


NL = chr(10)   # spelled out: these tests compare exact report text

# --- the patient block -----------------------------------------------------
#
# The report used to be anonymous: findings and an impression, with nothing
# saying which patient they belonged to. Every path that produces report text
# now puts the scan header on top, and the one case that must NOT is a report
# with no content -- a page carrying only a patient's name reads as an empty
# report rather than as no report, which is the wrong thing to find in a
# folder of real ones.

HEADER = ("Anil Verma (60 years / Male)" + NL
          + "Patient ID: TEST-003" + NL
          + "Referring Physician: Dr. N. Joshi" + NL
          + "Study Date: 2026-08-19" + NL
          + "Examination: HRCT Chest")

titled = assemble(ORDER, TITLES, {"findings": "Tree in bud opacities."}, HEADER)
check("the patient block is at the very top",
      titled.startswith("Anil Verma (60 years / Male)"), titled)
check("every line of it survives",
      all(line in titled for line in HEADER.split(NL)), titled)
check("the findings still follow it",
      titled.index("Patient ID: TEST-003") < titled.index("FINDINGS:"), titled)
check("the block is separated from the report by a blank line",
      "Examination: HRCT Chest" + NL + NL + "FINDINGS:" in titled, repr(titled))

check("a report with no header is unchanged",
      assemble(ORDER, TITLES, {"findings": "Tree in bud opacities."})
      == assemble(ORDER, TITLES, {"findings": "Tree in bud opacities."}, ""),
      "the header argument is not optional in practice")

check("a header with nothing under it is not a report",
      assemble(ORDER, TITLES, {"findings": "", "impression": ""}, HEADER) == "",
      repr(assemble(ORDER, TITLES, {}, HEADER)))

check("a blank header is ignored rather than left as empty lines",
      assemble(ORDER, TITLES, {"findings": "Nodules."}, "   " + NL + "  ")
      == "FINDINGS:" + NL + "Nodules.",
      repr(assemble(ORDER, TITLES, {"findings": "Nodules."}, "  ")))

check("editing a section does not disturb the block",
      assemble(ORDER, TITLES, {"findings": "Edited by the doctor."}, HEADER)
      .startswith(HEADER), "the header must not be editable through sections")


if __name__ == "__main__":
    failures = [r for r in _results if not r[0]]
    for ok, name, detail in _results:
        if not ok:
            print(f"  FAIL  {name}\n        {detail}")
    print(f"\n{len(_results) - len(failures)}/{len(_results)} passed")
    sys.exit(1 if failures else 0)
