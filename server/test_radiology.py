"""Tests for context detection and the report safety guards.

No LLM runs here. What these test is whether the pipeline *notices* -- whether
it picks the right template, whether it refuses to pick one when the evidence
is thin, and whether the guards catch the specific mutations that make a
generated radiology report dangerous rather than merely wrong.

The failing cases are the ones a model actually produces under pressure: a
laterality flip, a vertebral level off by one, a lobe swapped, a negation
dropped, a plausible extra finding. Each is checked against the dictation it
was supposedly built from, which is the only reference that means anything.

The passing cases matter just as much. A guard that fires on correct reports is
a guard the department turns off, and then it is not there when it is right --
so every mutation below has a matching clean version that must survive.

The eight scenarios in section 26 of the specification are covered at the end.

Run: venv\\Scripts\\python.exe test_radiology.py
"""

import sys

from radiology import context, dicom_context, registry, validate
from radiology.parse import format_report, parse_report
from radiology.parse import normalise_sentence as normalise

_results: list[tuple[bool, str, str]] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    _results.append((bool(condition), name, detail))


def checks_for(result: validate.Result, kind: str) -> list[validate.Finding]:
    return [f for f in result.findings if f.check == kind]


def errors(result: validate.Result) -> list[validate.Finding]:
    return [f for f in result.findings if f.severity == "error"]


# --------------------------------------------------------------------------
# The dictations, all in the specification's own clinical territory.
# --------------------------------------------------------------------------

TB = ("HRCT of the chest shows multiple tree in bud nodules seen in the right upper lobe "
      "and bilateral lower lobes with associated bronchial wall thickening. Few cavitary "
      "lesions are seen in the right upper lobe. Findings are suggestive of active "
      "infective process, likely tuberculosis.")

SPINE = ("MRI of the lumbosacral spine shows a diffuse disc bulge at L4-L5 causing bilateral "
         "neural foraminal narrowing. There is a lesion in the T3 vertebral body measuring "
         "1.2 cm. No canal stenosis is seen.")

BRAIN = ("MRI brain shows a few T2 hyperintense foci in the periventricular white matter. "
         "The ventricular system is normal in size. No midline shift. No abnormal "
         "enhancement is seen.")

CHEST_XRAY = ("X-ray chest PA view. Both lung fields are clear. The cardiac size is normal. "
              "No pleural effusion is seen.")


# --------------------------------------------------------------------------
# Templates mined from the department's own reports
# --------------------------------------------------------------------------

templates = registry.templates()
check("templates were mined from the corpus", len(templates) >= 40, f"{len(templates)} loaded")
check("exemplars were mined from the corpus", len(registry.exemplars()) >= 400,
      f"{len(registry.exemplars())} loaded")

for expected in ("CT_CHEST", "MR_BRAIN", "CT_BRAIN", "MR_LUMBOSACRAL_SPINE", "CR_CHEST"):
    check(f"template {expected} exists", expected in templates)

# The department has no Recommendation section and calls its history section
# Clinical Profile. A template that invented either would ask the doctor to
# fill in something their reports do not have.
ct_chest = templates.get("CT_CHEST", {})
section_ids = [s["id"] for s in ct_chest.get("sections", [])]
check("CT chest has no invented recommendation section", "recommendation" not in section_ids,
      str(section_ids))
check("CT chest uses clinical_profile", "clinical_profile" in section_ids, str(section_ids))
check("CT chest requires findings",
      any(s["id"] == "findings" and s["required"] for s in ct_chest.get("sections", [])))

# A plain radiograph genuinely has no technique paragraph in this department.
cr_chest_ids = [s["id"] for s in templates.get("CR_CHEST", {}).get("sections", [])]
check("chest radiograph template does not require a technique paragraph",
      "technique" not in cr_chest_ids or
      not next(s for s in templates["CR_CHEST"]["sections"] if s["id"] == "technique")["required"],
      str(cr_chest_ids))


# --------------------------------------------------------------------------
# Context detection
# --------------------------------------------------------------------------

d = context.detect(TB)
check("TB dictation selects the CT chest template", d.template_id == "CT_CHEST", str(d.template_id))
check("TB dictation is named HRCT Chest", d.examination == "HRCT Chest", d.examination)
check("TB dictation does not need confirmation", not d.needs_confirmation, str(d.reason))

d = context.detect(SPINE)
check("spine dictation selects the lumbosacral spine template",
      d.template_id == "MR_LUMBOSACRAL_SPINE", str(d.template_id))

d = context.detect(BRAIN)
check("brain dictation selects the MRI brain template", d.template_id == "MR_BRAIN", str(d.template_id))

d = context.detect(CHEST_XRAY)
check("radiograph dictation selects the chest radiograph template",
      d.template_id == "CR_CHEST", str(d.template_id))

# DICOM outranks the dictation, and supplies what the dictation left out.
d = context.detect("There are tree in bud nodules in the right upper lobe.", dicom_context.SAMPLE)
check("DICOM context identifies the study when the dictation does not",
      d.template_id == "CT_CHEST" and d.source == "dicom", f"{d.template_id}/{d.source}")

# A dictation naming a different modality from the header is a genuine
# conflict, and resolving it silently is how a report ends up on the wrong study.
d = context.detect("Ultrasound of the abdomen shows a normal liver.", dicom_context.SAMPLE)
check("a DICOM/dictation modality conflict asks for confirmation",
      d.needs_confirmation and "dictation says" in (d.reason or ""), str(d.reason))

# Nothing identifiable must not become a guess.
d = context.detect("There is a small lesion which appears benign.")
check("an unidentifiable examination asks rather than guesses", d.needs_confirmation, str(d.reason))

# CT chest and HRCT chest share a template here, so the specification's
# ambiguous case resolves rather than prompting -- but a body part the
# department has no template for must still stop.
d = context.detect("CT of the tail shows nothing.")
check("an examination with no template asks for confirmation", d.needs_confirmation, str(d.reason))


# --------------------------------------------------------------------------
# The guards
# --------------------------------------------------------------------------

# Clean: a faithful report of the TB dictation must pass every check.
clean = {
    "findings": ("Multiple tree-in-bud nodules are seen in the right upper lobe and bilateral "
                 "lower lobes with associated bronchial wall thickening. Few cavitary lesions "
                 "are seen in the right upper lobe."),
    "impression": "Findings are suggestive of an active infective process, likely tuberculosis.",
}
result = validate.validate(TB, clean)
check("a faithful report raises no errors", result.ok,
      "; ".join(str(f) for f in errors(result)))

# Invented finding -- the specification's own example of what must not happen.
invented = dict(clean)
invented["findings"] += " Associated mediastinal lymphadenopathy is present."
result = validate.validate(TB, invented)
check("an invented finding is caught", checks_for(result, "provenance"),
      "; ".join(str(f) for f in result.findings))

# Laterality flip.
flipped = {"findings": "Cavitary lesions are seen in the left upper lobe."}
result = validate.validate("Cavitary lesions are seen in the right upper lobe.", flipped)
check("a right-to-left flip is caught", checks_for(result, "laterality"),
      "; ".join(str(f) for f in result.findings))

# Anatomy swap.
lobe = {"findings": "Cavitary lesions are seen in the right lower lobe."}
result = validate.validate("Cavitary lesions are seen in the right upper lobe.", lobe)
check("upper lobe becoming lower lobe is caught", checks_for(result, "anatomy"),
      "; ".join(str(f) for f in result.findings))

# Vertebral level.
level = {"findings": "There is a lesion in the T4 vertebral body measuring 1.2 cm."}
result = validate.validate(SPINE, level)
check("T3 becoming T4 is caught", checks_for(result, "vertebral_levels"),
      "; ".join(str(f) for f in result.findings))

# Dose/size mutation.
size = {"findings": "There is a lesion in the T3 vertebral body measuring 2.1 cm."}
result = validate.validate(SPINE, size)
check("a changed measurement is caught",
      checks_for(result, "numbers") or checks_for(result, "measurements"),
      "; ".join(str(f) for f in result.findings))

# Negation dropped -- the specification's test 6.
positive = {"findings": "Both lung fields are clear. The cardiac size is normal. "
                        "A pleural effusion is seen."}
result = validate.validate(CHEST_XRAY, positive)
check("a negative finding turned positive is caught",
      checks_for(result, "negation") or checks_for(result, "provenance"),
      "; ".join(str(f) for f in result.findings))

negation_kept = {"findings": "Both lung fields are clear. The cardiac size is normal. "
                             "No pleural effusion is seen."}
result = validate.validate(CHEST_XRAY, negation_kept)
check("a preserved negative finding is not flagged", result.ok,
      "; ".join(str(f) for f in errors(result)))
check("naming the study is not treated as a dropped finding",
      not [f for f in result.findings if f.check == "coverage"],
      "; ".join(str(f) for f in result.findings))

# Bilateral is a legitimate reading of both sides named, and must not flag.
both = {"findings": "Bilateral lower lobe nodules are seen."}
result = validate.validate("Nodules are seen in the right lower lobe and the left lower lobe.", both)
check("bilateral for both sides named is not flagged", not checks_for(result, "laterality"),
      "; ".join(str(f) for f in result.findings))

# Technique is template boilerplate, not a claim about the patient, and must
# not be required to trace back to the dictation.
technique = {"technique": "Serial axial sections of the thorax were studied before and after "
                          "administration of IV contrast."}
result = validate.validate(TB, technique)
check("template technique wording is exempt from provenance",
      not checks_for(result, "provenance"), "; ".join(str(f) for f in result.findings))


# --------------------------------------------------------------------------
# The report parser, over the department's own layouts
# --------------------------------------------------------------------------

parsed = parse_report(
    "CLINICAL PROFILE: H/O cough with expectoration.\r"
    "TECHNIQUE:\rSerial axial sections of the thorax were studied.\r"
    "FINDINGS:\rTree in bud opacities are noted in the right upper lobe.\r"
    "IMPRESSION: CECT thorax study reveals.\rLikely tubercular.\r"
)
check("a filed report parses into its four sections",
      set(parsed["sections"]) == {"clinical_profile", "technique", "findings", "impression"},
      str(sorted(parsed["sections"])))

# 40% of the department's reports have no headings at all.
headerless = parse_report(
    "X RAY CHEST (PA VIEW)\rBoth lung fields are clear.\rThe cardiac size is normal.\r"
    "IMPRESSION:\rNo abnormality.\r"
)
check("a headerless report still yields findings and impression",
      headerless["sections"].get("findings") and headerless["sections"].get("impression"),
      str(sorted(headerless["sections"])))
check("a centred title is recognised", headerless["title"] == "X RAY CHEST (PA VIEW)",
      str(headerless["title"]))

# Organ labels inside an ultrasound's findings are fields, not sections.
us = parse_report(
    "FINDINGS:\rLIVER: Normal in size and echotexture.\rSpleen: Normal.\r"
    "IMPRESSION: No significant abnormality.\r"
)
check("organ labels do not become sections",
      set(us["sections"]) == {"findings", "impression"}, str(sorted(us["sections"])))
check("organ labels are kept as field labels", "LIVER" in [l.upper() for l in us["field_labels"]],
      str(us["field_labels"]))
check("organ label text is not lost", "echotexture" in us["sections"]["findings"])

rendered = format_report({"findings": "A.", "impression": "B."}, ["findings", "impression"])
check("rendering uses the department's uppercase headings",
      "FINDINGS:" in rendered and "IMPRESSION:" in rendered, rendered)


# --------------------------------------------------------------------------
# Specification section 26, scenario by scenario
# --------------------------------------------------------------------------

check("spec test 1 - CT chest / TB selects the right template",
      context.detect(TB).template_id == "CT_CHEST")
check("spec test 2 - MRI brain selects the right template",
      context.detect(BRAIN).template_id == "MR_BRAIN")
check("spec test 3 - CT brain selects the right template",
      context.detect("NCCT brain shows no intracranial haemorrhage.").template_id == "CT_BRAIN")
check("spec test 4 - MRI spine preserves vertebral levels",
      bool(checks_for(validate.validate(SPINE, level), "vertebral_levels")))

# Test 5 is the spoken self-correction. Resolving it is the model's job; what
# is testable without one is that the guards do not punish a correct
# resolution, and do catch the wrong one.
SELF_CORRECT = "There is a lesion in T4, sorry, T3 vertebral body."
check("spec test 5 - the retracted value is dropped from the reference",
      "T4" not in validate.strip_self_corrections(SELF_CORRECT),
      validate.strip_self_corrections(SELF_CORRECT))
check("spec test 5 - the corrected value survives",
      "T3" in validate.strip_self_corrections(SELF_CORRECT),
      validate.strip_self_corrections(SELF_CORRECT))
check("spec test 5 - keeping only the corrected level raises nothing at all",
      not validate.validate(SELF_CORRECT,
                            {"findings": "There is a lesion in the T3 vertebral body."}).findings,
      str(validate.validate(SELF_CORRECT,
                            {"findings": "There is a lesion in the T3 vertebral body."}).findings))
check("spec test 5 - keeping the RETRACTED level is caught",
      bool(checks_for(validate.validate(SELF_CORRECT,
                                        {"findings": "There is a lesion in the T4 vertebral body."}),
                      "vertebral_levels")))
check("spec test 5 - a level never dictated is still caught",
      bool(checks_for(validate.validate(SELF_CORRECT,
                                        {"findings": "There is a lesion in the T5 vertebral body."}),
                      "vertebral_levels")))
check("a sentence with no self-correction is left alone",
      validate.strip_self_corrections(TB) == TB)
check("spec test 6 - negation preserved", validate.validate(CHEST_XRAY, negation_kept).ok)
check("spec test 7 - low confidence asks rather than guessing",
      context.detect("There is a small lesion.").needs_confirmation)
# Test 8 -- general dictation still working -- is covered by desktop/test_guards.py,
# which exercises the untouched pipeline.


# --------------------------------------------------------------------------
# Post-processing, against what the model actually did on the test dictations
# --------------------------------------------------------------------------

from radiology.report_builder import (  # noqa: E402
    _drop_duplicated_impression, _drop_exemplar_leakage, _drop_meta_commentary,
)

# Observed: the doctor said "fever and chronic cough for three weeks" and the
# model filed a sentence copied out of the department's tuberculosis report.
EXEMPLAR = ("CLINICAL PROFILE:\nH/O cough with expectoration.\n\n"
            "FINDINGS:\nTree in bud opacities forming consolidation are noted in the "
            "anterior segment of right upper lobe.")
DICTATED = ("Clinical history of fever and chronic cough for three weeks. CECT thorax shows "
            "patchy consolidation in the right upper lobe.")

leaked = _drop_exemplar_leakage(
    {"clinical_profile": "H/O cough with expectoration.",
     "findings": "Patchy consolidation is noted in the right upper lobe."},
    EXEMPLAR, DICTATED,
)
check("a sentence copied from the example report is removed",
      leaked["clinical_profile"] == "", repr(leaked["clinical_profile"]))
check("a genuinely dictated finding survives the leak check",
      "consolidation" in leaked["findings"], repr(leaked["findings"]))

kept = _drop_exemplar_leakage(
    {"findings": "Tree in bud opacities are noted in the right upper lobe."},
    EXEMPLAR,
    "Tree in bud opacities are noted in the right upper lobe.",
)
check("a dictated sentence resembling the example is kept",
      "tree in bud" in kept["findings"].lower(), repr(kept["findings"]))

# Observed: the doctor gave no impression and the model copied the findings.
FINDINGS = ("MRI brain shows a few T2 hyperintense foci in the periventricular white matter. "
            "The ventricular system is normal in size. No midline shift.")
duplicated = _drop_duplicated_impression({"findings": FINDINGS, "impression": FINDINGS})
check("an impression that repeats the findings verbatim is blanked",
      duplicated["impression"] == "", repr(duplicated["impression"]))

summarised = _drop_duplicated_impression(
    {"findings": FINDINGS, "impression": "Periventricular white matter changes."})
check("a real impression summarising the findings is kept",
      summarised["impression"] == "Periventricular white matter changes.")

# The hybrid the model produces once it has been told not to copy: enough
# dictated words to pass provenance and the whole-sentence leak check, with one
# clinical term carried over from the example. Observed on test dictation 5.
from radiology.report_builder import _borrowed_terms  # noqa: E402

HYBRID_EXEMPLAR = "CLINICAL PROFILE:\nH/O cough with expectoration."
HYBRID_SAID = "Clinical history of fever and chronic cough for three weeks."

borrowed = _borrowed_terms(
    {"clinical_profile": "Cough with expectoration for three weeks."},
    HYBRID_EXEMPLAR, HYBRID_SAID)
check("a clinical term carried over from the example is caught",
      [w for _, w in borrowed] == ["expectoration"], str(borrowed))

check("a faithful sentence borrows nothing",
      _borrowed_terms({"clinical_profile": "Fever and chronic cough for three weeks."},
                      HYBRID_EXEMPLAR, HYBRID_SAID) == [], "false positive")

check("inflecting the doctor's own word is not borrowing",
      _borrowed_terms({"findings": "A nodule is seen."},
                      "Nodules are seen in the right upper lobe.",
                      "There are nodules in the right upper lobe.") == [],
      "singular/plural false positive")

house = registry.boilerplate_words()
check("house-style filler is derived from the corpus, not listed by hand",
      all(registry.stem(w) in house for w in ("noted", "seen", "normal", "appears")),
      "filler words should be ignored")
check("clinical terms are not treated as filler",
      not any(registry.stem(w) in house
              for w in ("expectoration", "tuberculosis", "lymphadenopathy")),
      "clinical words must stay checkable")

check("commentary about an empty section is blanked",
      _drop_meta_commentary(
          {"impression": "The radiologist did not provide an impression."})["impression"] == "")
check("a section mixing a finding with a remark is left for provenance to flag",
      _drop_meta_commentary(
          {"impression": "Likely tubercular. Not dictated further."})["impression"] != "")


# --------------------------------------------------------------------------
# The standard lines: completing a report the doctor only partly dictated
# --------------------------------------------------------------------------

from radiology import scaffold  # noqa: E402

ct_chest_standard = (templates.get("CT_CHEST", {}).get("standard_lines") or {}).get("findings", [])
check("standard lines were mined for CT chest", len(ct_chest_standard) >= 3,
      str(ct_chest_standard))
check("the standard lines are the department's normals, not one patient's findings",
      all("nodul" not in l.lower() and "cavit" not in l.lower() for l in ct_chest_standard),
      str(ct_chest_standard))

filled, added = scaffold.apply(templates["CT_CHEST"], {"findings": "Tree in bud nodules "
                                                                   "in the right upper lobe."}, TB)
check("standard lines are appended to a dictated finding", added.get("findings"),
      str(added))
check("the dictated finding stays first",
      filled["findings"].startswith("Tree in bud nodules"), filled["findings"][:60])
check("every appended line is reported as appended",
      all(line in filled["findings"] for line in added["findings"]))

# The safety rule: nothing is asserted about a structure the doctor spoke about.
_, suppressed = scaffold.apply(
    templates["CT_CHEST"],
    {"findings": "There is bronchial wall thickening."},
    "There is bronchial wall thickening.")
check("no standard line is added about a structure the doctor mentioned",
      not any("bronchial" in l.lower() for l in suppressed.get("findings", [])),
      str(suppressed.get("findings")))

_, effusion = scaffold.apply(
    templates["CT_CHEST"],
    {"findings": "A large right pleural effusion is seen."},
    "A large right pleural effusion is seen.")
check("the report does not call the pleura clear when an effusion was dictated",
      not any("pleural" in l.lower() for l in effusion.get("findings", [])),
      str(effusion.get("findings")))

# Laterality names a side, not a structure, and must not suppress anything.
_, lateral = scaffold.apply(
    templates["CT_CHEST"],
    {"findings": "Nodules in bilateral lower lobes."},
    "Nodules in bilateral lower lobes.")
check("saying 'bilateral' does not suppress the pleural line",
      any("pleural" in l.lower() for l in lateral.get("findings", [])),
      str(lateral.get("findings")))

# A line the doctor already has must not be duplicated.
already = "Bilateral pleural spaces are clear"
_, dupe = scaffold.apply(templates["CT_CHEST"], {"findings": already}, "chest is normal")
check("a standard line already present is not added twice",
      not any(normalise(l) == normalise(already) for l in dupe.get("findings", [])),
      str(dupe.get("findings")))


# --------------------------------------------------------------------------
# Recognising the examination from the disease, with no scan named
# --------------------------------------------------------------------------
#
# A radiologist describing what they see does not always say which scan they
# are looking at. The archive answers it: filed by pathology, every report
# knows its own modality, so a description of a disease finds the report this
# department wrote for that disease.

from radiology.report_builder import _split_impression  # noqa: E402

d = context.detect("A pregnant women is there in hospital for sonography.")
check("a pregnancy scan is recognised as an obstetric ultrasound",
      d.template_id == "US_OBSTETRIC", str(d.template_id))

d = context.detect("There is a subdural haemorrhage with midline shift.")
check("a subdural haemorrhage finds the CT brain format",
      d.template_id == "CT_BRAIN", str(d.template_id))
check("recognising it from the archive asks for confirmation", d.needs_confirmation)
check("the report it was recognised from is named", d.inferred_from, str(d.inferred_from))

d = context.detect("Tree in bud nodules with cavitation in the right upper lobe.")
check("a description of tuberculosis finds the CT chest format",
      d.template_id == "CT_CHEST", str(d.template_id))

# Vertebral levels name the region. Before this, a dictation giving levels but
# no region went to whichever spine template scored highest, which was the
# cervical one for a lumbar disc.
d = context.detect("Disc bulge at L4-L5 with bilateral neural foraminal narrowing.")
check("L4-L5 is recognised as a lumbosacral study",
      d.template_id == "MR_LUMBOSACRAL_SPINE", str(d.template_id))
check("naming the region beats the levels mentioned inside it",
      context.detect(SPINE).template_id == "MR_LUMBOSACRAL_SPINE",
      "a lumbosacral study mentioning T3 is still lumbosacral")

# An examination the doctor did name must not be second-guessed by the archive.
d = context.detect("MRI brain shows periventricular white matter changes.")
check("a named examination is not overridden by what it resembles",
      d.template_id == "MR_BRAIN" and d.inferred_from is None, str(d.inferred_from))


# --------------------------------------------------------------------------
# The conclusion belongs in the impression
# --------------------------------------------------------------------------

split = _split_impression({
    "findings": ("Tree in bud nodules are seen in the right upper lobe. Few cavitary lesions "
                 "are noted. Findings are suggestive of active infective process, likely "
                 "tuberculosis."),
    "impression": "",
})
check("a concluding sentence moves to the impression",
      "suggestive of" in split["impression"], repr(split["impression"]))
check("the observations stay in the findings",
      "Tree in bud nodules" in split["findings"] and "suggestive" not in split["findings"],
      repr(split["findings"]))

check("a report of pure observation keeps an empty impression",
      _split_impression({"findings": "Both lung fields are clear. The cardiac size is normal.",
                         "impression": ""})["impression"] == "")

check("an impression the model already wrote is not overruled",
      _split_impression({"findings": "Nodules are seen. Suggestive of infection.",
                         "impression": "Infective etiology."})["impression"] == "Infective etiology.")

check("a findings section that is nothing but a conclusion is left alone",
      _split_impression({"findings": "Suggestive of infection.", "impression": ""})["findings"]
      == "Suggestive of infection.")


# --------------------------------------------------------------------------
# The formats the department authored, and how they are laid out
# --------------------------------------------------------------------------

from radiology.parse import render_sections  # noqa: E402

authored = registry.formats()
check("every modality the department wrote a format for is loaded",
      set(authored) == {"CR", "CT", "DX", "MG", "MR", "US", "XA"}, str(sorted(authored)))

# The formats differ in shape, and the differences are the department's own
# decisions rather than anything this code chose. CT and MR are their detailed
# formats; the rest are short.
ct_ids = [s["id"] for s in authored["CT"]["sections"]]
check("the CT format is the department's detailed shape",
      ct_ids == ["clinical_profile", "technique", "findings", "impression"], str(ct_ids))

mr_ids = [s["id"] for s in authored["MR"]["sections"]]
check("the MR format matches CT's shape", mr_ids == ct_ids, str(mr_ids))

cr_ids = [s["id"] for s in authored["CR"]["sections"]]
check("the X-ray format has technique but no clinical profile",
      cr_ids == ["technique", "findings", "impression"], str(cr_ids))

for code in ("DX", "MG", "US"):
    ids = [s["id"] for s in authored[code]["sections"]]
    check(f"the {code} format opens with Scan Type",
          ids == ["scan_type", "findings", "impression"], str(ids))

xa_ids = [s["id"] for s in authored["XA"]["sections"]]
check("the angiography format is a procedure note, not a report",
      xa_ids == ["procedure_name", "performed_by", "procedure_notes", "adv"], str(xa_ids))

# DX and CR are both plain radiography, and the mined templates merge them --
# but the department authored a separate document for each, so they must not be
# collapsed back together.
check("DX and CR are kept apart",
      authored["DX"]["template_id"] != authored["CR"]["template_id"])
check("a DX study is not filed under the CR format",
      context.detect("Fracture of the distal radius.",
                     {"modality": "DX", "body_part": "WRIST"}).modality == "DX")

# Layout is the department's instruction too.
for code in ("CR", "CT", "DX", "MG", "MR", "US"):
    sections = {s["id"]: s for s in authored[code]["sections"]}
    check(f"{code} findings are bullets", sections["findings"]["render"] == "bullets")
    check(f"{code} impression is numbered", sections["impression"]["render"] == "numbered")

check("the instruction in brackets is kept for the prompt",
      "grouped by region" in
      next(s for s in authored["CT"]["sections"] if s["id"] == "findings")["guidance"])
check("the patient list is not imported as a format",
      not any("patient" in t["template_id"].lower() for t in authored.values()),
      str(sorted(authored)))

ct = authored["CT"]
d = context.detect("Both lung fields are clear.", forced_modality="CR")
check("naming a format still resolves a modality", d.modality == "CR", str(d.modality))


# --- rendering --------------------------------------------------------------

rendered = render_sections(ct, {
    "findings": ("Tree in bud nodules in the right upper lobe.\n"
                 "A cavitary lesion in the left lower lobe."),
    "impression": "Active tuberculosis.\nSuggest sputum AFB.",
    "clinical_profile": "Fever and cough for three weeks.",
})
check("bullets are applied to the findings",
      rendered["findings"].count("\u2022") == 2, repr(rendered["findings"]))
check("the impression is numbered",
      rendered["impression"].startswith("1. ") and "2. " in rendered["impression"],
      repr(rendered["impression"]))
check("a paragraph section is left as prose",
      rendered["clinical_profile"] == "Fever and cough for three weeks.",
      repr(rendered["clinical_profile"]))

# A marker the model wrote itself must not be doubled up.
doubled = render_sections(ct, {"impression": "- Active tuberculosis.\n- Suggest sputum AFB."})
check("a model-written marker is stripped before numbering",
      "1. Active" in doubled["impression"] and "- Active" not in doubled["impression"],
      repr(doubled["impression"]))

check("one finding is not given a lone bullet",
      "\u2022" not in render_sections(ct, {"findings": "A single finding."})["findings"])


# --- coverage: a dictated finding that never reaches the report -------------

SAID_THREE = ("Tree in bud nodules are seen in the right upper lobe. There is a cavitary "
              "lesion in the left lower lobe. Mediastinal lymph nodes are enlarged.")

dropped = validate.validate(
    SAID_THREE, {"findings": "Tree in bud nodules are seen in the right upper lobe."})
missed = [f.detail for f in dropped.findings if f.check == "coverage"]
check("a dropped finding is named", len(missed) == 2, str(missed))
check("the dropped finding is quoted back",
      any("cavitary" in m for m in missed), str(missed))
check("a complete report raises no coverage finding",
      not [f for f in validate.validate(SAID_THREE, {"findings": SAID_THREE}).findings
           if f.check == "coverage"])
check("rewording a finding is not treated as dropping it",
      not [f for f in validate.validate(
          "There is a cavitary lesion in the left lower lobe.",
          {"findings": "A cavitary lesion is noted in the left lower lobe."}).findings
          if f.check == "coverage"])


# --------------------------------------------------------------------------
# The shoulder MRI dictated against a CT chest patient
#
# One real dictation, three separate failures, all of which reached the doctor
# as a report in the wrong format with two sentences missing and two warnings
# that were not true. Each is pinned here.
# --------------------------------------------------------------------------

SHOULDER = (
    "Chronic right shoulder pain and weakness, especially during overhead activities "
    "for 3 months. Pain started after gym workout accompanied by a clicking sensation "
    "and a feeling of joint instability. Multi-planar, multi-sequence MRI of the right "
    "shoulder was performed without intravenous contrast. Sequences include T1, T2 and "
    "PD fat saturated images in axial, sagittal and coronal planes. Fluid signal "
    "intensity is seen extending through the distal tendon footprint, consistent with "
    "full thickness tear measuring 1.2 cm in anterior-posterior dimension, mild tendon "
    "retraction is noted, no significant muscle atrophy."
)

# 1. The worklist had a CT chest open. The header used to win outright, so an
#    MRI shoulder was filed in the CT format, labelled "MRI Chest", and no MR
#    format appeared among the candidates for the doctor to correct it to.
conflicted = context.detect(SHOULDER, {"modality": "CT", "body_part": "CHEST"})
check("a dictated modality beats a contradicting scan header",
      conflicted.modality == "MR", str(conflicted.modality))
check("and takes the body part with it",
      (conflicted.body_part or "").lower() == "shoulder", str(conflicted.body_part))
check("so the examination name is not a hybrid of the two",
      conflicted.examination == "MRI Shoulder", conflicted.examination)
check("the conflict is still raised, not resolved silently",
      conflicted.needs_confirmation, "a conflict must always reach the doctor")
check("and the reason names both sides and what to do",
      "CT" in (conflicted.reason or "") and "MRI" in (conflicted.reason or "")
      and "patient" in (conflicted.reason or "").lower(), str(conflicted.reason))
check("an MR format is now among the candidates",
      any(c.template_id.startswith("MR") for c in conflicted.candidates[:3]),
      str([c.template_id for c in conflicted.candidates[:3]]))

# A header that says nothing about the modality is not a conflict, and a
# header that agrees still supplies everything it used to.
agreeing = context.detect("HRCT chest shows tree in bud nodules.",
                          {"modality": "CT", "body_part": "CHEST"})
check("an agreeing header is untouched",
      agreeing.modality == "CT" and not agreeing.reason, str(agreeing.reason))

# Saying the format out loud outranks both: it is an instruction about filing
# this report, not an observation about the images.
forced = context.detect(SHOULDER, {"modality": "CT", "body_part": "CHEST"},
                        forced_modality="CT")
check("a format asked for out loud still wins",
      forced.modality == "CT", str(forced.modality))

# 2. T1 and T2 are the two commonest MRI sequences and the first two thoracic
#    vertebrae. Every MRI report names its sequences, so reading them as levels
#    warned on every one of them that the report had dropped T1 and T2.
levels = validate._levels
numbers = validate._numbers

check("sequences listed in a technique line are not vertebrae",
      levels("Sequences include T1, T2 and PD fat saturated images in axial, "
             "sagittal and coronal planes.") == {},
      str(levels("Sequences include T1, T2 and PD fat saturated images.")))
check("nor are their digits loose numbers",
      numbers("Sequences include T1, T2 and PD fat saturated images.") == {},
      str(numbers("Sequences include T1, T2 and PD fat saturated images.")))
check("a real level in the same sentence as a sequence survives",
      dict(levels("T2 weighted images show a disc bulge at T11-T12.")) ==
      {"T11": 1, "T12": 1},
      str(dict(levels("T2 weighted images show a disc bulge at T11-T12."))))
check("T1-T2 as a range is a range, whatever else the sentence says",
      set(levels("Disc bulge at T1-T2 with cord compression on T2 weighted images.")) ==
      {"T1", "T2"},
      str(dict(levels("Disc bulge at T1-T2 on T2 weighted images."))))
check("levels above T2 are untouched",
      dict(levels("There is a lesion in T3 and another at L4-L5.")) ==
      {"T3": 1, "L4": 1, "L5": 1},
      str(dict(levels("There is a lesion in T3 and another at L4-L5."))))
check("D and T still name the same vertebra",
      dict(levels("Wedge compression of D12 vertebral body.")) == {"T12": 1},
      str(dict(levels("Wedge compression of D12."))))
check("a measurement beside a level is still a number",
      dict(numbers("Lesion measuring 1.2 cm at T7.")) == {"1.2": 1},
      str(dict(numbers("Lesion measuring 1.2 cm at T7."))))
check("the guard still catches a level the doctor did not dictate",
      [f for f in validate.validate("Lesion at T3.", {"findings": "Lesion at T4."}).findings
       if f.check == "vertebral_levels"])

# 3. Told to describe the technique, the model added "Slice thickness was not
#    specified" -- commentary on the dictation, which reads in a filed report
#    as the radiologist having noted the omission. It is not deleted, because
#    the section has real content in it; it is flagged.
commentary = validate.validate(
    "Multi-planar MRI of the right shoulder was performed without contrast.",
    {"technique": "Multi-planar MRI of the right shoulder was performed without "
                  "contrast. Slice thickness was not specified."})
flagged = [f for f in commentary.findings if f.check == "commentary"]
check("commentary among real sentences is flagged", flagged,
      str([str(f) for f in commentary.findings]))
check("and quoted back so the doctor can find it",
      flagged and "Slice thickness" in flagged[0].detail, str(flagged))
check("it is a warning, not a block",
      flagged and flagged[0].severity == "warning", str(flagged))
check("a technique the doctor actually dictated raises nothing",
      not [f for f in validate.validate(
          "The patient could not be positioned prone.",
          {"technique": "The patient could not be positioned prone."}).findings
          if f.check == "commentary"])


# --------------------------------------------------------------------------
# Style examples for the authored formats
#
# The seven formats the department actually uses were getting no example at
# all: exemplars are filed under the mined template ids, and an authored
# format's id matches none of them. Giving them the detected examination's
# examples turned out to need two more things -- a guard that catches a
# verbatim copy, and an example shown as wording rather than as a report.
# --------------------------------------------------------------------------

NL = chr(10)

from radiology.report_builder import (  # noqa: E402
    _drop_exemplar_leakage, _style_sample)

# The authored formats can borrow the mined examination's examples only
# because they agree on section ids. If that ever stops being true the
# examples silently render empty, so it is asserted rather than assumed.
_authored = registry.authored_for("MR")
_mined = registry.get("MR_SHOULDER")
if _authored and _mined:
    check("an authored format shares its section ids with the mined one",
          {x["id"] for x in _authored["sections"]} <= {x["id"] for x in _mined["sections"]}
          or {x["id"] for x in _mined["sections"]} <= {x["id"] for x in _authored["sections"]},
          f"{[x['id'] for x in _authored['sections']]} vs {[x['id'] for x in _mined['sections']]}")

# The copy that got through. Same examination, so it shares the vocabulary of
# the doctor's own technique line -- planes, sequences, "performed" -- and
# scored 0.55 against the transcript as a whole, above the 0.5 the old test
# needed. Against the sentences actually dictated it scores 0.33.
DICTATED = ("Multi-planar, multi-sequence MRI of the right shoulder was performed "
            "without intravenous contrast. Sequences include T1, T2 and PD fat "
            "saturated images in axial, sagittal and coronal planes.")
EXAMPLE = ("TECHNIQUE:" + NL +
           "Multiplanar multiecho MRI of right shoulder has been performed using on "
           "PD images - axial , sag and coronal , gradient axial , T1W sag sequences.")
COPIED = ("Multiplanar multiecho MRI of right shoulder has been performed using on "
          "PD images - axial , sag and coronal , gradient axial , T1W sag sequences.")

check("a verbatim copy of the example is dropped",
      not _drop_exemplar_leakage({"technique": COPIED}, EXAMPLE, DICTATED)["technique"].strip(),
      repr(_drop_exemplar_leakage({"technique": COPIED}, EXAMPLE, DICTATED)["technique"]))
check("the doctor's own technique survives the same guard",
      _drop_exemplar_leakage({"technique": DICTATED}, EXAMPLE, DICTATED)["technique"].strip(),
      "a dictated sentence must never be removed")

# The case the narrow rule has to protect: a doctor whose own words happen to
# match the department's standard sentence almost exactly. Close to the
# example, but equally close to what was said, so it stays.
SAID_STANDARD = "The glenohumeral joint is normally maintained. The glenoid labrum are intact."
check("wording the doctor actually used is kept even when it matches the example",
      _drop_exemplar_leakage({"findings": SAID_STANDARD},
                             "FINDINGS:" + NL + SAID_STANDARD,
                             SAID_STANDARD)["findings"].strip() == SAID_STANDARD)

# The example is shown as sentences, not as a filled-in report. Shown as a
# report, a 3B model reproduced its layout: the history went under FINDINGS,
# the findings under IMPRESSION, and the two sections the example left thin
# came back empty.
SAMPLE_SOURCE = {"sections": {
    "clinical_profile": "c/o pain in left shoulder",
    "technique": "Multiplanar multiecho MRI of right shoulder has been performed.",
    "findings": "Mild thickening of the supraspinatus tendon near its insertion.",
    "impression": "Tendinosis with low grade partial tear.",
}}
sample = _style_sample(SAMPLE_SOURCE, {"name": "MR Format", "sections": []})
check("the style sample carries no section headings",
      "CLINICAL PROFILE" not in sample.upper() and "FINDINGS:" not in sample.upper(),
      repr(sample))
check("it carries the findings wording",
      "supraspinatus tendon" in sample, repr(sample))
check("and the impression wording",
      "low grade partial tear" in sample, repr(sample))
check("it leaves out the example's clinical profile",
      "left shoulder" not in sample, repr(sample))
check("and its technique, which is the line most often copied whole",
      "Multiplanar multiecho" not in sample, repr(sample))
check("no example at all is an empty sample, not a crash",
      _style_sample(None, {"name": "MR Format", "sections": []}) == "")


if __name__ == "__main__":
    failures = [r for r in _results if not r[0]]
    for ok, name, detail in _results:
        if not ok:
            print(f"  FAIL  {name}\n        {detail}")
    print(f"\n{len(_results) - len(failures)}/{len(_results)} passed")
    sys.exit(1 if failures else 0)
