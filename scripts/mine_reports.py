"""Build the template set and the exemplar index from the department's reports.

Run once, and again whenever the report library changes. It is a build step
rather than a runtime one: the output is data the app reads, so a machine
running VG Vox needs neither Word nor this script.

    server\\venv\\Scripts\\python.exe scripts\\mine_reports.py \\
        --reports "file\\PACS Scan Reports" --out server\\radiology

The input is 644 .doc files in the department's own library, filed by
*pathology* -- koch.doc, ARDS.doc, budd chiari.doc -- rather than by
examination. That is the useful thing about them and the awkward one. Useful,
because a report already written the way this department writes it is worth
more than any instruction given to a model about tone. Awkward, because the
examination type is not in the filename and has to be read out of the text,
and the PACS folder the file sits in cannot be trusted: 15 of the 644 sit under
the wrong modality, including an ultrasound abdomen filed under CR.

Two things come out:

  templates/*.json   the section skeleton for a modality/body-part pair,
                     with `required` set from how consistently the department
                     actually fills that section in.

  data/exemplars.json  every report, labelled and parsed, so the mapper can
                     retrieve the closest one and follow its phrasing.

Extraction needs Microsoft Word, because these are pre-2007 binary .doc files
(OLE compound documents) and there is no dependable pure-Python reader for
them. Word is driven read-only through COM. Pass --text-dir to skip extraction
and mine an already-extracted directory instead.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))

from radiology import taxonomy  # noqa: E402
from radiology.parse import (  # noqa: E402
    CANONICAL_ORDER, SECTION_TITLES, normalise_sentence, parse_report,
)
from radiology.parse import sentences as parse_sentences  # noqa: E402

# Word's COM interface, driven from PowerShell. Kept as a string rather than a
# file so the script stays self-contained, and read-only (the third Open
# argument) so mining can never modify the department's library.
EXTRACT_PS1 = r"""
param([string]$Root, [string]$OutDir)
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$word = New-Object -ComObject Word.Application
$word.Visible = $false
$word.DisplayAlerts = 0
foreach ($f in Get-ChildItem $Root -File -Recurse | Where-Object { $_.Extension -match '^\.docx?$' }) {
    $safe = ($f.BaseName -replace '[^\w\- ]', '_').Trim()
    $out = Join-Path $OutDir "$($f.Directory.Name)__$safe.txt"
    if (Test-Path $out) { continue }
    try {
        $doc = $word.Documents.Open($f.FullName, $false, $true)
        [System.IO.File]::WriteAllText($out, $doc.Content.Text, [System.Text.Encoding]::UTF8)
        $doc.Close(0)
    } catch { Write-Output "FAIL $($f.FullName): $($_.Exception.Message)" }
}
$word.Quit()
[System.Runtime.InteropServices.Marshal]::ReleaseComObject($word) | Out-Null
"""

# A report has to look like a report before it is allowed to teach the system
# anything. The corpus contains scheduling notes ("SEND PT 1/7/15 , 9 AM") and
# a handful of near-empty files, and an exemplar that is not a report would be
# retrieved and imitated exactly like one that is.
MIN_EXEMPLAR_CHARS = 120


def extract(reports: Path, text_dir: Path) -> None:
    text_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", suffix=".ps1", delete=False, encoding="utf-8") as fh:
        fh.write(EXTRACT_PS1)
        script = fh.name
    print(f"extracting {reports} -> {text_dir} (via Word COM)")
    result = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script,
         "-Root", str(reports), "-OutDir", str(text_dir)],
        capture_output=True, text=True,
    )
    for line in (result.stdout or "").splitlines():
        if line.startswith("FAIL"):
            print(f"  {line}")
    Path(script).unlink(missing_ok=True)


def classify(title: str | None, body: str, folder: str) -> dict:
    """Label one report with modality, contrast phase, body part, examination.

    The title carries the examination when it exists ("CECT ABDOMEN AND
    PELVIS"), and the department also names the study inside the impression --
    "CECT thorax study reveals" -- which is why that phrasing is pulled out and
    searched first. Only when neither is present does this fall back to the
    whole body text, where a stray "the patient's previous CT" can mislead it.
    """
    reveals = ""
    m = re.search(r"([A-Za-z0-9 \-/]{3,45}?)\s+study reveals", body, re.I)
    if m:
        reveals = m.group(1)

    # Strongest signal first. The folder name is last and advisory only.
    for scope in (reveals, title or "", body[:400], body):
        if not scope:
            continue
        modality, modality_hit = taxonomy.detect_modality(scope)
        if modality:
            break
    else:
        modality, modality_hit = None, None

    for scope in (reveals, title or "", body[:600], body):
        if not scope:
            continue
        body_part, body_hit = taxonomy.detect_body_part(scope)
        if body_part:
            break
    else:
        body_part, body_hit = None, None

    contrast, _ = taxonomy.detect_contrast(f"{reveals} {title or ''} {body[:400]}")
    prefix, _ = taxonomy.detect_exam_prefix(f"{reveals} {title or ''} {body[:400]}")

    folder_modality = {"CR": "CR", "DX": "CR", "XA": "XA", "CT": "CT",
                       "MR": "MR", "US": "US", "MG": "MG"}.get(folder)

    return {
        "modality": modality or folder_modality,
        "modality_from_text": modality is not None,
        "modality_hit": modality_hit,
        "folder_modality": folder_modality,
        "contrast": contrast,
        "body_part": body_part,
        "body_part_hit": body_hit,
        "examination": taxonomy.examination_name(modality or folder_modality, body_part, prefix),
    }


def mine(text_dir: Path, out_dir: Path) -> None:
    files = sorted(text_dir.glob("*.txt"))
    if not files:
        raise SystemExit(f"no extracted text in {text_dir}")

    exemplars = []
    groups: dict[str, list[dict]] = defaultdict(list)
    skipped = Counter()
    disagreed = 0

    for path in files:
        folder = path.name.split("__", 1)[0]
        raw = path.read_text(encoding="utf-8", errors="replace")
        parsed = parse_report(raw)
        body = "\n".join(parsed["sections"].values())

        if len(body) < MIN_EXEMPLAR_CHARS:
            skipped["too short to be a report"] += 1
            continue

        label = classify(parsed["title"], body, folder)
        if not label["modality"] or not label["body_part"]:
            skipped["modality or body part unidentifiable"] += 1
            continue
        if label["modality_from_text"] and label["folder_modality"] and \
                label["modality"] != label["folder_modality"]:
            disagreed += 1

        entry = {
            "source": path.name,
            "template_id": taxonomy.template_id(label["modality"], label["body_part"]),
            "title": parsed["title"],
            "sections": parsed["sections"],
            "field_labels": parsed["field_labels"][:24],
            **{k: label[k] for k in ("modality", "contrast", "body_part", "examination")},
        }
        exemplars.append(entry)
        groups[entry["template_id"]].append(entry)

    templates = build_templates(groups)

    (out_dir / "data").mkdir(parents=True, exist_ok=True)
    (out_dir / "templates").mkdir(parents=True, exist_ok=True)
    for stale in (out_dir / "templates").glob("*.json"):
        stale.unlink()

    (out_dir / "data" / "exemplars.json").write_text(
        json.dumps({"count": len(exemplars), "exemplars": exemplars}, indent=1, ensure_ascii=False),
        encoding="utf-8",
    )
    for template in templates:
        (out_dir / "templates" / f"{template['template_id']}.json").write_text(
            json.dumps(template, indent=2, ensure_ascii=False), encoding="utf-8"
        )

    print(f"\nread      {len(files)} files")
    for reason, n in skipped.most_common():
        print(f"  skipped {n:4}  {reason}")
    print(f"exemplars {len(exemplars)}")
    print(f"templates {len(templates)}")
    print(f"\n{disagreed} reports sit in a PACS folder that disagrees with their text "
          f"(classified from the text)")
    print("\ntemplate                        reports  sections")
    for t in sorted(templates, key=lambda t: -t["exemplar_count"]):
        sections = ",".join(s["id"] for s in t["sections"])
        print(f"  {t['template_id']:28}  {t['exemplar_count']:5}  {sections}")


def build_templates(groups: dict[str, list[dict]]) -> list[dict]:
    """One template per modality/body-part pair, shaped by its own reports.

    `required` is not a judgement call: a section is required when the
    department fills it in more often than not for this examination. That keeps
    the review UI honest -- a chest radiograph really has no technique
    paragraph, and marking one required would flag every normal report.
    """
    templates = []
    for template_id, entries in sorted(groups.items()):
        if len(entries) < 2:
            # A single report is an anecdote. It stays in the exemplar index --
            # where it can still be retrieved for phrasing -- but it does not
            # get to define a template on its own.
            continue

        counts = Counter()
        for e in entries:
            for section in e["sections"]:
                counts[section] += 1

        merged = counts.get("findings_and_impression", 0)
        total = len(entries)

        sections = []
        for section in CANONICAL_ORDER:
            n = counts.get(section, 0)
            if section in ("findings", "impression"):
                n += merged
            if n == 0:
                continue
            sections.append({
                "id": section,
                "title": SECTION_TITLES[section],
                "required": n > total / 2,
                "seen_in": n,
            })

        if not sections:
            continue

        standard = _standard_lines(entries)
        example = max(entries, key=lambda e: len(json.dumps(e["sections"])))
        labels = Counter()
        for e in entries:
            for label in e["field_labels"]:
                labels[re.sub(r"\s+", " ", label.strip().title())] += 1

        templates.append({
            "template_id": template_id,
            "name": f"{taxonomy.MODALITY_NAMES.get(entries[0]['modality'], entries[0]['modality'])} "
                    f"{entries[0]['body_part']}",
            "modality": entries[0]["modality"],
            "body_part": entries[0]["body_part"],
            "examinations": sorted({e["examination"] for e in entries}),
            "sections": sections,
            # Organ checklist, kept only when the department uses one
            # consistently -- it is a real feature of ultrasound reporting and
            # noise everywhere else.
            "field_labels": [l for l, n in labels.most_common(20) if n > total / 3],
            "standard_lines": standard,
            "exemplar_count": total,
            "example_source": example["source"],
        })
    return templates


# A line has to be this common among a template's own reports before it counts
# as the department's standard wording rather than one patient's finding. Set
# from the corpus: "Bilateral pleural spaces are clear" appears in most CT
# chest reports, while "A 3.5x3.5 cm thick walled cavity is noted" appears in
# one. Too low and a patient's disease becomes boilerplate, which is the worst
# thing this file could produce.
STANDARD_LINE_SHARE = 0.30
STANDARD_LINE_MIN = 3


def _looks_like_a_statement(line: str) -> bool:
    """Whether a frequently-repeated line is a sentence or part of a form.

    Not every report in the archive is prose. The obstetric and Doppler studies
    are filled-in forms -- "BRAIN PARENCHYMA", "FOUR CHAMBERED", "Fetal
    Biometry: AFI:" -- and those labels repeat across every report of their
    kind, so frequency alone promotes them to standard lines. Dropped into a
    findings paragraph they produce a report that reads like a blank form,
    which is worse than one with fewer standard lines in it.

    A statement, here, starts like a sentence and is not a label: it has a
    capital and then lower case, does not end in a colon, and carries enough
    letters to be saying something.
    """
    line = line.strip()
    if len(line) < 20:
        return False
    if line.rstrip().endswith(":"):
        return False
    letters = [c for c in line if c.isalpha()]
    if len(letters) < 12:
        return False
    # A form label is set in capitals; a sentence is not.
    if sum(c.isupper() for c in letters) > len(letters) * 0.6:
        return False
    # A line that trails off into a conjunction or preposition is a form whose
    # blanks were filled with numbers this parser dropped: "Single live
    # intrauterine gestational sac of mean gestational age weeks and". Read
    # back into a report it is not a statement, it is a gap.
    last = re.sub(r"[^a-z]", "", line.split()[-1].lower()) if line.split() else ""
    if last in {"and", "or", "of", "with", "in", "at", "the", "a", "an", "is",
                "are", "to", "for", "by", "on", "from", "measuring", "shows"}:
        return False

    # A fragment left by splitting mid-sentence starts lower case.
    return line[:1].isupper()


def _standard_lines(entries: list[dict]) -> dict[str, list[str]]:
    """The lines this department writes on nearly every report of this study.

    These are the negatives and normals a radiologist does not dictate because
    they are assumed -- "Rest of the lung fields appear clear", "No evidence of
    mediastinal lymphadenopathy" -- and the reason a dictation of one sentence
    can become a full report.

    Frequency is doing something specific and safety-critical here. It is the
    only thing separating the department's standard wording from the findings
    of whichever patient the exemplar happens to describe, and copying the
    latter into a new report would be importing someone else's disease. A line
    earns its place by appearing in at least a third of the reports for this
    examination, and at least three of them.
    """
    total = len(entries)
    if total < STANDARD_LINE_MIN:
        return {}

    counts: dict[tuple[str, str], int] = {}
    surface: dict[tuple[str, str], str] = {}
    order: dict[tuple[str, str], float] = {}

    for entry in entries:
        for section, text in entry["sections"].items():
            seen_here = set()
            lines = parse_sentences(text)
            for position, line in enumerate(lines):
                key = (section, normalise_sentence(line))
                if not key[1] or key in seen_here:
                    continue
                seen_here.add(key)
                counts[key] = counts.get(key, 0) + 1
                surface.setdefault(key, line.strip())
                # Averaged position, so the reconstructed block keeps the order
                # the department writes them in rather than frequency order.
                order[key] = order.get(key, 0.0) + position / max(len(lines), 1)

    threshold = max(STANDARD_LINE_MIN, total * STANDARD_LINE_SHARE)
    chosen: dict[str, list[tuple[float, str]]] = {}
    for key, count in counts.items():
        if count < threshold:
            continue
        section, _ = key
        if not _looks_like_a_statement(surface[key]):
            continue
        chosen.setdefault(section, []).append((order[key] / count, surface[key]))

    return {section: [line for _, line in sorted(lines)]
            for section, lines in chosen.items()}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--reports", type=Path, help="folder of .doc/.docx reports")
    ap.add_argument("--text-dir", type=Path, help="use already-extracted .txt instead")
    ap.add_argument("--out", type=Path, default=Path("server/radiology"))
    args = ap.parse_args()

    text_dir = args.text_dir
    if text_dir is None:
        if not args.reports:
            ap.error("pass --reports or --text-dir")
        text_dir = args.out / "data" / "_extracted"
        extract(args.reports, text_dir)

    mine(text_dir, args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
