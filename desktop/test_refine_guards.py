"""Tests for the guards that police the refinement pass.

The refiner rewrites clinical text with no review step behind it in plain
dictation mode, so what matters is not whether it improves the wording but
whether a bad refinement is caught. Three of the four cases below are drawn
from real dictations.

The false-positive cases carry equal weight. A guard that rejects every genuine
cleanup means the refinement pass is effectively off, and the context errors it
exists to fix come back.

Run: venv\\Scripts\\python.exe -m desktop.test_refine_guards
"""

import sys

from .refine import _reject

_results: list[tuple[bool, str, str]] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    _results.append((bool(condition), name, detail))


# The real one. A 40-second appendicitis dictation came back without its last
# sentence, and every existing guard passed it: no number changed, no drug was
# named, and 435/540 characters is a ratio of 0.80.
APPENDIX = ("Acute right lower quadrant abdominal pain for 24 hours. Pain began pre-umblical, "
            "migrated to RLQ, associated with nausea and low-grade fever. Distended appendix in "
            "the RLQ measuring 11 mm in diameter. Prominent circumferential wall enhancement and "
            "surrounding mycentric fat strandings are present. Liver, Gallbladder, Spleen, "
            "Pancreas and Kidneys are normal. Small amount of free fluid noted in the right "
            "paracolic gutter, no free air. Findings highly suggestive of acute appendicitis "
            "without evidence of perforation.")
TRUNCATED = APPENDIX[:APPENDIX.rindex(" Findings highly")] + "."

reason = _reject(APPENDIX, TRUNCATED)
check("a dropped final sentence is rejected", reason is not None, str(reason))
check("the rejection names the sentence that went missing",
      "appendicitis" in (reason or ""), str(reason))
check("the length ratio alone would not have caught it",
      0.45 < len(TRUNCATED) / len(APPENDIX) < 1.6,
      f"ratio {len(TRUNCATED) / len(APPENDIX):.2f}")

# A sentence dropped from the middle is the same failure.
middle = APPENDIX.replace("Liver, Gallbladder, Spleen, Pancreas and Kidneys are normal. ", "")
check("a dropped middle sentence is rejected", _reject(APPENDIX, middle) is not None)

# And the failures the original three guards were built for.
check("a changed number is rejected",
      _reject("Tab Metformin 500 mg twice a day for ten days.",
              "Tab Metformin 1000 mg twice a day for ten days.") is not None)
check("a changed drug name is rejected",
      _reject("Tab Metformin 500 mg BD.", "Tab Metronidazole 500 mg BD.") is not None)
check("an empty refinement is rejected", _reject("Some text here.", "") is not None)
check("truncating halfway is rejected",
      _reject(APPENDIX, APPENDIX[:len(APPENDIX) // 3]) is not None)


# --- and the cleanups that must survive ------------------------------------

check("filler removal is accepted",
      _reject("so um i i wanted to to say that the the report is is ready for gujrat goverment",
              "So the report is ready for Gujarat Government.") is None,
      "the pass exists to do exactly this")
check("a corrected spelling still counts as the doctor's word",
      _reject("the report is ready for gujrat goverment",
              "The report is ready for Gujarat Government.") is None)
check("punctuation and casing only is accepted",
      _reject("both lung fields are clear the cardiac size is normal no pleural effusion",
              "Both lung fields are clear. The cardiac size is normal. No pleural effusion.")
      is None)
check("an unchanged transcript is accepted", _reject(APPENDIX, APPENDIX) is None)
check("rewording without loss is accepted",
      _reject("There is a distended appendix measuring 11 mm in diameter.",
              "A distended appendix is seen, measuring 11 mm in diameter.") is None)


if __name__ == "__main__":
    failures = [r for r in _results if not r[0]]
    for ok, name, detail in _results:
        if not ok:
            print(f"  FAIL  {name}\n        {detail}")
    print(f"\n{len(_results) - len(failures)}/{len(_results)} passed")
    sys.exit(1 if failures else 0)
