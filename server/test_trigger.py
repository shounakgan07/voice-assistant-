"""Tests for the spoken format request.

Two failures matter here and they pull in opposite directions. A trigger that
does not fire leaves the doctor with plain text when they asked for a report --
annoying, and obvious the moment it happens. A trigger that fires when it
should not files an ordinary sentence as a clinical report, and the phrase that
caused it gets read back as a finding. So the non-triggering cases below carry
as much weight as the triggering ones, and the dose case is not a curiosity:
`MG` is mammography and `mg` is milligrams.

Run: venv\Scripts\python.exe test_trigger.py
"""

import sys

from radiology import context, trigger

_results: list[tuple[bool, str, str]] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    _results.append((bool(condition), name, detail))


# --- the codes the department files by ------------------------------------

for said, expected in [
    ("Refer the CT format. Tree in bud nodules in the right upper lobe.", "CT"),
    ("Refer the MR format. Disc bulge at L4-L5.", "MR"),
    ("Refer the CR format. Both lung fields are clear.", "CR"),
    ("Refer the US format. Liver is normal in echotexture.", "US"),
    ("Refer the MG format. Dense breast tissue.", "MG"),
    ("Refer the XA format. Normal coronary angiogram.", "XA"),
    # DX is plain radiography and shares the CR templates.
    ("Refer the DX format. Fracture of the distal radius.", "CR"),
]:
    t = trigger.find(said)
    check(f"{expected} is requested by name", t is not None and t.modality == expected,
          str(t.modalities if t else None))

# --- the ways a radiologist actually says it ------------------------------

for said in [
    "Refer the CT format. Nodules are seen.",
    "refer to the ct format. Nodules are seen.",
    "Please refer to the CT format. Nodules are seen.",
    "Use the CT format. Nodules are seen.",
    "Use CT template. Nodules are seen.",
    "Nodules are seen in the right upper lobe. Refer the CT format.",
    "Make it in the CT format. Nodules are seen.",
]:
    t = trigger.find(said)
    check(f"recognised: {said[:38]!r}", t is not None and t.modality == "CT",
          str(t.modalities if t else None))

# --- and the ways that must NOT be a request ------------------------------

for said in [
    "The previous CT showed a nodule which has now enlarged.",
    "Tab Metformin 500 mg twice a day for five days.",
    "Both lung fields are clear. No pleural effusion is seen.",
    "MRI brain shows periventricular white matter changes.",
    "Compared with the ultrasound done last week.",
    "The patient was given 40 mg of pantoprazole.",
]:
    check(f"not a request: {said[:38]!r}", trigger.find(said) is None,
          str(trigger.find(said)))

# --- the instruction never reaches the report ------------------------------

t = trigger.find("Refer the CT format. Tree in bud nodules are seen in the right upper lobe.")
check("the instruction is cut from the transcript",
      "format" not in t.transcript.lower() and "refer" not in t.transcript.lower(),
      repr(t.transcript))
check("the findings survive the cut",
      t.transcript == "Tree in bud nodules are seen in the right upper lobe.",
      repr(t.transcript))

t = trigger.find("Tree in bud nodules in the right upper lobe. Use the CT format.")
check("a trailing instruction leaves no doubled full stop",
      t.transcript == "Tree in bud nodules in the right upper lobe.", repr(t.transcript))

t = trigger.find("Refer the CT format.")
check("an instruction with no findings leaves an empty transcript",
      t.transcript == "", repr(t.transcript))

# --- naming two formats is a question, not a choice ------------------------

t = trigger.find("Refer the CR or MR format. There is a lesion.")
check("both named formats are reported", t.modalities == ["CR", "MR"], str(t.modalities))
check("naming two formats picks neither", t.modality is None)
check("naming two formats is marked ambiguous", t.ambiguous)

# --- a requested format outranks what the words suggest --------------------

# The dictation says MRI; the doctor asked for the CT format. The request wins,
# because it is the one source that is not an inference.
d = context.detect("Brain shows a hyperdense lesion.", forced_modality="CT")
check("a requested format decides the modality", d.modality == "CT", str(d.modality))
check("the body part still comes from the dictation", d.body_part == "Brain", str(d.body_part))
check("a requested format selects that template", d.template_id == "CT_BRAIN",
      str(d.template_id))
check("a requested format is reported as requested", d.source == "requested", d.source)
check("asking for a format does not then ask the doctor to confirm it",
      not d.needs_confirmation, str(d.reason))

# A request the archive cannot serve must still stop rather than substitute.
d = context.detect("There is a lesion.", forced_modality="XA")
check("a requested format with no identifiable body part asks",
      d.needs_confirmation, str(d.reason))


if __name__ == "__main__":
    failures = [r for r in _results if not r[0]]
    for ok, name, detail in _results:
        if not ok:
            print(f"  FAIL  {name}\n        {detail}")
    print(f"\n{len(_results) - len(failures)}/{len(_results)} passed")
    sys.exit(1 if failures else 0)
