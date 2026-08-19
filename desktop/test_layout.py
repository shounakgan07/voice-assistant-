"""Tests for laying a plain dictation out.

The dangerous failure here is not an ugly bullet, it is a lost word. This runs
over clinical text with no review step behind it, so the property that has to
hold on every input is that layout moved the text and did not change it: same
words, same order, same numbers.

The other half of the suite is restraint. A paragraph broken into bullets
nobody asked for is harder to read than the paragraph was, so prose has to
survive as prose, one medicine has to stay a sentence, and "second dose" must
not be mistaken for the second item in a list.

Run: venv\\\\Scripts\\\\python.exe -m desktop.test_layout
"""

import re
import sys

from .layout import format_dictation

_results: list[tuple[bool, str, str]] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    _results.append((bool(condition), name, detail))


# Words layout is allowed to consume, because they are instructions to the tool
# rather than anything said about the patient.
INSTRUCTIONS = {
    "new", "next", "line", "paragraph", "para", "bullet", "point", "item",
    "firstly", "secondly", "thirdly", "fourthly", "lastly", "finally",
}


def words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def check_nothing_lost(name: str, said: str) -> str:
    """Every clinical word survives; only instructions may disappear."""
    out = format_dictation(said)
    from collections import Counter

    lost = Counter(words(said)) - Counter(words(out))
    real = {w for w in lost if w not in INSTRUCTIONS}
    check(f"{name}: no clinical word is lost", not real, f"lost {sorted(real)}")
    return out


# --- prescriptions: one line per medicine ---------------------------------

out = check_nothing_lost(
    "prescription",
    "Tab Metformin 500 mg BD for ten days Tab Pantoprazole 40 mg OD before food "
    "Syrup Ascoril 10 ml TDS")
check("each medicine gets its own bullet", out.count("•") == 3, repr(out))
check("the dose stays with its drug", "Metformin 500 mg BD" in out, repr(out))
check("every number survives", all(n in out for n in ("500", "40", "10", "ten")), repr(out))

out = check_nothing_lost(
    "prescription with a lead-in",
    "Patient advised the following Tab Paracetamol 650 mg SOS Cap Omeprazole 20 mg OD")
check("the lead-in is not bulleted",
      out.splitlines()[0].startswith("Patient advised"), repr(out))
check("only the medicines are bulleted", out.count("•") == 2, repr(out))

check("one medicine is not made into a list",
      "•" not in format_dictation("Tab Paracetamol 650 mg three times a day for five days"))


# --- the doctor asking for a list out loud --------------------------------

out = check_nothing_lost(
    "spoken bullets",
    "Advice as follows bullet point continue current medication next point review "
    "after one week next point avoid oily food")
check("spoken bullets become bullets", out.count("•") == 3, repr(out))
check("the cue words are removed",
      "bullet" not in out.lower() and "next point" not in out.lower(), repr(out))

out = check_nothing_lost(
    "spoken new lines",
    "Complaints are fever since three days new line cough with expectoration new line body ache")
check("new line becomes a line break", out.count("\n") >= 2, repr(out))
check("the words new line are removed", "new line" not in out.lower(), repr(out))

out = check_nothing_lost(
    "new paragraph",
    "Patient is comfortable today new paragraph Advised to continue the same treatment")
check("new paragraph becomes a blank line", "\n\n" in out, repr(out))
check("no bullets are added to a paragraph break", "•" not in out, repr(out))


# --- enumeration ------------------------------------------------------------

out = check_nothing_lost(
    "enumeration",
    "Firstly the patient has fever secondly there is a cough finally advised rest")
check("an enumeration is numbered, not bulleted",
      "1." in out and "2." in out and "3." in out and "•" not in out, repr(out))
check("the ordinal words are consumed",
      "firstly" not in out.lower() and "secondly" not in out.lower(), repr(out))


# --- restraint: what must NOT become a list --------------------------------

prose = ("the patient has been having fever since three days with associated cough "
         "and body ache")
out = format_dictation(prose)
check("prose stays prose", "•" not in out and "\n" not in out, repr(out))
check("prose gets a capital letter", out.startswith("The patient"), repr(out))

for said in [
    "The second dose was given after the first dose was tolerated well",
    "Advised to review after one week and then continue the same treatment",
    "There is tenderness in the right lower quadrant with guarding",
]:
    out = format_dictation(said)
    check(f"not a list: {said[:40]!r}", "•" not in out and "1." not in out, repr(out))


# --- clinical content is never altered --------------------------------------

out = format_dictation("Tab Metformin 500 mg BD Tab Atorvastatin 20 mg HS")
check("laterality, doses and units are untouched",
      "500 mg" in out and "20 mg" in out and "BD" in out and "HS" in out, repr(out))

out = format_dictation("No pleural effusion is seen new line No pneumothorax")
check("a negative finding survives layout",
      out.lower().count("no ") == 2, repr(out))

check("empty input is returned unchanged", format_dictation("") == "")
check("whitespace only is returned unchanged", format_dictation("   ") == "   ")


if __name__ == "__main__":
    failures = [r for r in _results if not r[0]]
    for ok, name, detail in _results:
        if not ok:
            print(f"  FAIL  {name}\n        {detail}")
    print(f"\n{len(_results) - len(failures)}/{len(_results)} passed")
    sys.exit(1 if failures else 0)
