"""Tests for the note verification guards.

The LLM is not invoked. What needs testing is whether fabrication is *detected*,
and that question is answered by feeding the verifier notes that are known-bad
and known-good. Every failing case below is a real output observed from
Qwen2.5-3B-Instruct, not an invented one.

The false-positive cases matter as much as the detections. A verifier that
flags correct notes gets ignored, and then it is not there when it is right.

Run: venv\\Scripts\\python.exe test_note_builder.py
"""

import sys

from note_builder import _verify, _verify_frequencies, _verify_narrative

_results: list[tuple[bool, str, str]] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    _results.append((bool(condition), name, detail))


def note(**overrides) -> dict:
    base = {
        "subjective": "", "objective": "", "assessment": "", "plan": "",
        "medications": [], "not_captured": [],
    }
    return {**base, **overrides}


BARE_RX = "Tab Amoxicillin 500 mg TDS for 5 days after food and Tab Paracetamol 650 mg SOS."
FULL_NOTE = (
    "Patient is a 34 year old male with fever since 3 days and sore throat. On examination "
    "temperature is 101.2, throat is congested, chest is clear. Diagnosis acute pharyngitis. "
    "Advise Tab Atorvastatin 20 mg at bedtime and review after 5 days."
)

# --------------------------------------------------------------------------
# Fabricated findings — observed from Qwen2.5-3B given only a prescription
# --------------------------------------------------------------------------

fabricated = note(subjective="cough, fever, no history provided, duration unknown")
found = {f["term"] for f in _verify_narrative(fabricated, BARE_RX)}
check("invented 'fever' is caught", "fever" in found, f"found={found}")
check("invented 'cough' is caught", "cough" in found, f"found={found}")

# --------------------------------------------------------------------------
# Fabricated drugs
# --------------------------------------------------------------------------

invented_drug = note(medications=[{"drug": "Azithromycin", "strength": "500 mg"}])
check("invented drug is caught",
      [m["drug"] for m in _verify(invented_drug, BARE_RX)] == ["Azithromycin"],
      f"{_verify(invented_drug, BARE_RX)}")

real_drug = note(medications=[{"drug": "Amoxicillin", "strength": "500 mg"}])
check("dictated drug is not flagged", not _verify(real_drug, BARE_RX))

# A model normalising the spelling is not fabricating.
normalised = note(medications=[{"drug": "Amoxicillin", "strength": "500 mg"}])
check("spelling normalisation is not flagged",
      not _verify(normalised, "tab amoxycillin 500 mg tds"),
      f"{_verify(normalised, 'tab amoxycillin 500 mg tds')}")

# --------------------------------------------------------------------------
# Frequency contradictions — observed: TDS rendered as "twice daily"
# --------------------------------------------------------------------------

halved = note(plan="take Amoxicillin 500 mg twice daily after meals for 5 days")
conflicts = _verify_frequencies(halved, BARE_RX)
check("TDS rendered as 'twice daily' is caught",
      any(c["in_note"] == "twice daily" for c in conflicts), f"{conflicts}")
check("one entry per canonical frequency",
      len(conflicts) == len({c["in_note"] for c in conflicts}), f"{conflicts}")

faithful = note(plan="Amoxicillin 500 mg three times daily for 5 days after food")
check("faithful frequency is not flagged", not _verify_frequencies(faithful, BARE_RX),
      f"{_verify_frequencies(faithful, BARE_RX)}")

# SOS and PRN prescribe the same thing; rendering one as the other is correct.
prn = note(plan="Paracetamol 650 mg as needed")
check("SOS rendered as 'as needed' is not flagged",
      not _verify_frequencies(prn, BARE_RX), f"{_verify_frequencies(prn, BARE_RX)}")

# --------------------------------------------------------------------------
# Faithful full note must stay clean across every guard
# --------------------------------------------------------------------------

good = note(
    subjective="fever since 3 days, sore throat",
    objective="temperature 101.2, throat congested, chest clear",
    assessment="acute pharyngitis",
    plan="Atorvastatin 20 mg at bedtime, review in 5 days",
    medications=[{"drug": "Atorvastatin", "strength": "20 mg", "frequency": "HS"}],
)
check("faithful note: no invented findings", not _verify_narrative(good, FULL_NOTE),
      f"{_verify_narrative(good, FULL_NOTE)}")
check("faithful note: no invented drugs", not _verify(good, FULL_NOTE))
check("faithful note: no frequency conflicts", not _verify_frequencies(good, FULL_NOTE),
      f"{_verify_frequencies(good, FULL_NOTE)}")

# Empty sections are the correct output for an absent topic, never a finding.
check("empty sections produce no findings", not _verify_narrative(note(), BARE_RX))


if __name__ == "__main__":
    failures = [r for r in _results if not r[0]]
    for ok, name, detail in _results:
        if not ok:
            print(f"  FAIL  {name}\n        {detail}")
    print(f"\n{len(_results) - len(failures)}/{len(_results)} passed")
    sys.exit(1 if failures else 0)
