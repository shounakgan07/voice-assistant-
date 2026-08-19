"""Tests for the medical correction layer.

Run: venv\\Scripts\\python.exe test_corrector.py

The negative cases carry more weight than the positive ones. A missed
correction leaves the doctor's own words on screen for them to fix. A wrong
correction silently swaps one real drug for another, and the doctor has no
signal that anything happened. The suite is written so that a regression in
the second category fails loudly.
"""

import sys

from corrector import correct

PASS, FAIL = "PASS", "FAIL"
_results: list[tuple[str, str, str]] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    _results.append((PASS if condition else FAIL, name, detail))


def expect_contains(name: str, spoken: str, expected: str) -> None:
    out = correct(spoken).text
    check(name, expected in out, f"{spoken!r} -> {out!r} (wanted {expected!r})")


def expect_absent(name: str, spoken: str, forbidden: str) -> None:
    out = correct(spoken).text
    check(name, forbidden.lower() not in out.lower(), f"{spoken!r} -> {out!r} (must not contain {forbidden!r})")


def expect_unchanged(name: str, spoken: str) -> None:
    result = correct(spoken)
    drug_edits = [c for c in result.corrections if c.kind in ("phonetic", "alias")]
    check(name, not drug_edits,
          f"{spoken!r} -> {result.text!r}; unexpected {[(c.original, c.corrected) for c in drug_edits]}")


# --------------------------------------------------------------------------
# Positive: mishearings that must be recovered
# --------------------------------------------------------------------------

expect_contains("metformin from 'met foreman'",
                "tab met foreman five hundred mg b.d", "Metformin")
expect_contains("amoxicillin from 'a moxie sillin'",
                "a moxie sillin 500mg t.d.s", "Amoxicillin")
expect_contains("pantoprazole from 'panto puzzle'",
                "panto puzzle forty mg o.d", "Pantoprazole")
expect_contains("atorvastatin from 'author vast statin'",
                "author vast statin twenty mg h.s", "Atorvastatin")
expect_contains("paracetamol from 'para seat a mole'",
                "para seat a mole six fifty mg s.o.s", "Paracetamol")
expect_contains("telmisartan from 'tell me sartan'",
                "tell me sartan forty mg od", "Telmisartan")

# Dose and shorthand normalisation
expect_contains("'five hundred' digitised", "amoxicillin five hundred mg", "500")
expect_contains("'six fifty' reads as 650", "paracetamol six fifty mg", "650")
expect_contains("t.d.s normalised", "metformin 500 mg t.d.s", "TDS")
expect_contains("b.i.d folds to BD", "metformin 500 mg bid", "BD")
expect_contains("unit spacing", "pantoprazole 40mg od", "40 mg")
expect_contains("milligram word to symbol", "pantoprazole forty milligram", "40 mg")

# Devanagari drug names become Latin script, as a prescription requires
expect_contains("devanagari amoxicillin", "टैब अमॉक्सिसिलिन 500 mg", "Amoxicillin")
expect_contains("devanagari pantoprazole", "पैंटोप्राजोल 40 mg", "Pantoprazole")
expect_contains("devanagari metformin", "मेटफॉर्मिन 500 mg", "Metformin")

# --------------------------------------------------------------------------
# Negative: things that must survive untouched
# --------------------------------------------------------------------------

# Drug-class morphemes standing alone must never resolve to a specific drug.
expect_absent("bare 'statin' is not Nystatin", "patient is on a statin", "Nystatin")
expect_absent("bare 'cillin' is not a drug", "allergic to cillin group", "Penicillin V")
expect_absent("'acid' is not an acid drug", "complains of acid reflux", "Folic acid")

# Hindi function words must not become drugs.
expect_absent("'में तीन' is not Memantine", "दिन में तीन बार", "Memantine")
expect_unchanged("hindi symptom sentence untouched", "मरीज को तीन दिन से बुखार है")
expect_unchanged("marathi symptom sentence untouched", "रुग्णाला तीन दिवसांपासून ताप आहे")

# Ordinary clinical English must not be rewritten into drug names.
expect_unchanged("plain symptom sentence", "patient has fever and cough since three days")
expect_unchanged("examination findings", "chest clear, no added sounds, abdomen soft non tender")
expect_unchanged("plan wording", "review after five days and repeat the blood count")
expect_unchanged("common words", "take one tablet after food with plenty of water")

# Correctly spelled drugs must pass through without being reported as edits.
expect_unchanged("already-correct amoxicillin", "Amoxicillin 500 mg TDS")
expect_unchanged("already-correct pantoprazole", "Pantoprazole 40 mg OD")

# --------------------------------------------------------------------------
# Glued dosage forms
#
# Vocabulary priming makes Whisper spell the drug right but it frequently drops
# the word boundary, emitting "Tabamoxicillin". Observed directly against
# faster-whisper `tiny` on synthesised speech, not hypothetical.
# --------------------------------------------------------------------------

expect_contains("glued Tab is split", "Tabamoxicillin 500mg", "Tab Amoxicillin")
expect_contains("glued Cap is split", "Capgabapentin 300 mg hs", "Cap Gabapentin")
# Glued *and* misheard *and* split mid-name, all at once. Whisper `tiny`
# produced exactly this from synthesised speech for "Tab Atorvastatin 20 mg".
expect_contains("glued plus misheard plus split name",
                "Advise Tabatorvestat in 20mg at bedtime", "Tab Atorvastatin")

# The form itself must survive. A span match on "Cap Gabapentin" scores high
# against "Gabapentin" alone and used to swallow the capsule.
for _form, _line in [("Tab", "Tabamoxicillin 500mg"), ("Cap", "Capgabapentin 300 mg"),
                     ("Inj", "Inj Ceftriaxone 1 g iv"), ("Syp", "Syp Paracetamol 5 ml tds")]:
    check(f"{_form} survives correction", _form in correct(_line).text,
          f"{_line!r} -> {correct(_line).text!r}")

# Voiced/unvoiced confusion on the form. Whisper produced "Tapamoxicillin"
# from real audio; the final consonant of Tab/Cap is unvoiced in speech and ASR
# routinely picks the wrong one.
expect_contains("misheard 'Tap' glued", "Tapamoxicillin 500 mg", "Tab Amoxicillin")
expect_contains("misheard 'Tap' separate", "Tap Amoxicillin 500 mg", "Tab Amoxicillin")
expect_contains("misheard 'Cab' glued", "Cabgabapentin 300 mg", "Cap Gabapentin")
expect_contains("misheard 'Sip' becomes Syp", "Sip Paracetamol 5 ml", "Syp Paracetamol")

# ...but only when a drug follows. These form words are ordinary English too.
expect_unchanged("'injection' is not split", "take the injection now")
expect_unchanged("'capsules' is not split", "two capsules daily")
check("'tap water' is not a dosage form", "Tab" not in correct("turn on the tap water").text,
      correct("turn on the tap water").text)

# Dose and route must survive a drug correction.
check("dose survives", "500" in correct("Tab met foreman 500 bd").text,
      correct("Tab met foreman 500 bd").text)
check("route survives", "IV" in correct("Inj Ceftriaxone 1 g iv bd").text,
      correct("Inj Ceftriaxone 1 g iv bd").text)

# Casing is normalised to the canonical form without being reported as an edit.
_case = correct("amoxicillin 500 mg tds")
check("lowercase drug is canonicalised", "Amoxicillin" in _case.text, _case.text)
check("casing alone is not reported",
      not [c for c in _case.corrections if c.kind in ("phonetic", "alias")],
      f"corrections={[(c.original, c.corrected) for c in _case.corrections]}")


# --------------------------------------------------------------------------
# Review flagging
# --------------------------------------------------------------------------

_od = correct("metformin 500 mg od")
check("ambiguous OD is flagged for review",
      any(c.original.lower().strip(".") == "od" and not c.confident for c in _od.corrections),
      f"corrections={[(c.original, c.corrected, c.confident) for c in _od.corrections]}")

_offsets = correct("tab met foreman 500 mg bd")
check("correction offsets point at the right text",
      all(_offsets.text[c.start:c.end] == c.corrected for c in _offsets.corrections),
      f"text={_offsets.text!r} corrections={[(c.corrected, c.start, c.end) for c in _offsets.corrections]}")

# --------------------------------------------------------------------------
# Radiology dictation must not be turned into a prescription
# --------------------------------------------------------------------------
#
# Every case below was produced by this corrector on a real 3-minute MRI brain
# dictation, applied, and pasted into the doctor's document. They are the exact
# failure the module docstring calls the most dangerous thing this codebase
# could do -- a real drug name replacing a real anatomical word -- and they
# happened because the accept threshold sat at 82 while these scored 82 to 85.5.

expect_unchanged("collection is not Colchicine",
                 "Minimal collection is seen in right middle ear and mastoid air cells.")
expect_unchanged("normal in is not Normal saline",
                 "Brain parenchyma otherwise appears normal in signal intensity.")
expect_unchanged("echo is a pulse sequence, not an echocardiogram",
                 "T2Wi gradient echo and T2W coronal sequences.")
expect_unchanged("a collection in the pelvis stays a collection",
                 "There is a small collection in the pelvis.")

# The rest of a radiologist's working vocabulary, which sits between 51 and 77
# against the drug list and must never be reached for.
expect_unchanged("radiology vocabulary survives",
                 "The lesion shows intense enhancement with adjacent cortical erosion "
                 "and prominence of the temporal horn.")
expect_unchanged("vascular anatomy survives",
                 "Supplied by the right external carotid artery and drained by the "
                 "internal jugular vein.")

# And the corrections that matter still happen. If raising the threshold ever
# breaks one of these, the threshold moved too far rather than far enough.
expect_contains("met foreman is still Metformin", "Tab met foreman 500mg b.d", "Metformin")
expect_contains("hanto prazol is still Pantoprazole", "Hanto-Prazol 40mg", "Pantoprazole")
expect_contains("atorvestat is still Atorvastatin", "Tabatorvestat in 20mg", "Atorvastatin")
expect_contains("amoxycillin is still Amoxicillin", "cap amoxycillin 500 mg tds", "Amoxicillin")


# --------------------------------------------------------------------------

if __name__ == "__main__":
    failures = [r for r in _results if r[0] == FAIL]
    for status, name, detail in _results:
        if status == FAIL:
            print(f"  FAIL  {name}\n        {detail}")
    print(f"\n{len(_results) - len(failures)}/{len(_results)} passed")
    sys.exit(1 if failures else 0)
