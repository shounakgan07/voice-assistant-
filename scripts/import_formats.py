"""Turn the department's authored format documents into templates.

`scripts/mine_reports.py` derives templates from what the department has
already written. This reads the formats they have decided to write from now on:
one .docx per modality, each listing its sections in order, with the layout of
each section in brackets after it.

    Findings (bullet points, one finding per line)
    Impression (numbered list, most significant finding first)

Both kinds of template end up as JSON the pipeline reads, but they are kept in
separate directories and they do not mix. A mined template describes practice;
an authored one is an instruction, so when the doctor names a format out loud
the authored one wins outright -- and `mine_reports.py` deletes and rewrites
`templates/` on every run, which would take an authored file with it.

    server\\venv\\Scripts\\python.exe scripts\\import_formats.py

Needs Microsoft Word, like the miner, and for the same reason: it is the only
dependable reader for the department's documents. Run it again whenever a
format changes.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

# Which modality each document is for, taken from its filename. The department
# names these files by PACS modality code, so the code is what is matched.
#
# CR and DX are kept apart here even though both are plain radiography and the
# filed report corpus mixes them. The department has written a separate format
# for each, and a format is an instruction: if they wanted one format for both
# they would have written one document.
FILENAME_MODALITY = [
    (r"\bdx\b", "DX"),
    (r"\bcr\b|x\s*-?\s*ray|xray|radiograph", "CR"),
    (r"\bct\b|computed", "CT"),
    (r"\bmr\b|\bmri\b|magnetic", "MR"),
    (r"\bus\b|ultra\s?sound|sonograph", "US"),
    (r"\bmg\b|mammograph", "MG"),
    (r"\bxa\b|angiograph", "XA"),
]

# Documents in the format folder that are not formats. `patient_data.docx` is
# the test worklist and lives here because that is where the department put it.
NOT_A_FORMAT = re.compile(r"patient[\s_-]*data|worklist|readme", re.I)

# The layout instruction in brackets. Anything not recognised falls back to a
# paragraph, which is the shape a section has when nobody said otherwise.
RENDER_RULES = [
    (r"numbered\s+list|numbered", "numbered"),
    (r"bullet", "bullets"),
    (r"single\s+paragraph|paragraph", "paragraph"),
]


def modality_for(name: str) -> str | None:
    for pattern, modality in FILENAME_MODALITY:
        if re.search(pattern, name, re.I):
            return modality
    return None


def section_id(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", title.strip().lower()).strip("_")


def read_docx(path: Path) -> list[str]:
    """The document's lines, in order.

    .docx is a zip of XML, so this needs no Word and no library -- unlike the
    binary .doc the report library is written in.
    """
    with zipfile.ZipFile(path) as archive:
        xml = archive.read("word/document.xml").decode("utf-8", "replace")
    xml = re.sub(r"</w:p>", "\n", xml)
    xml = re.sub(r"<w:tab[^>]*/>", "\t", xml)
    xml = re.sub(r"<[^>]+>", "", xml)
    import html

    lines = [re.sub(r"\s+", " ", l).strip() for l in html.unescape(xml).split("\n")]
    return [l for l in lines if l]


def parse_format(path: Path) -> dict | None:
    modality = modality_for(path.stem)
    if not modality:
        print(f"  skipped {path.name}: no modality in the filename")
        return None

    sections = []
    for line in read_docx(path):
        # "Findings (bullet points, one finding per line)"
        match = re.match(r"^(?P<title>[^(]+?)\s*(?:\((?P<note>[^)]*)\))?\s*$", line)
        if not match:
            continue
        title = match.group("title").strip(" .:-")
        note = (match.group("note") or "").strip()
        if not title or len(title) > 60:
            continue

        render = "paragraph"
        for pattern, kind in RENDER_RULES:
            if re.search(pattern, note, re.I):
                render = kind
                break

        sections.append({
            "id": section_id(title),
            "title": title,
            "render": render,
            # The rest of the bracket is an instruction to the model: "grouped
            # by region", "most significant finding first". Kept verbatim and
            # passed into the prompt rather than interpreted here.
            "guidance": note,
            "required": section_id(title) in ("findings", "impression"),
        })

    if not sections:
        print(f"  skipped {path.name}: no sections found")
        return None

    return {
        "template_id": f"{modality}_AUTHORED",
        "name": re.sub(r"\s*\(\d+\)\s*$", "", path.stem).strip(),
        "modality": modality,
        "body_part": None,
        "authored": True,
        "source_document": path.name,
        "sections": sections,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--formats", type=Path, default=ROOT / "file" / "format")
    ap.add_argument("--out", type=Path, default=ROOT / "server" / "radiology" / "formats")
    args = ap.parse_args()

    if not args.formats.exists():
        raise SystemExit(f"no format documents at {args.formats}")

    args.out.mkdir(parents=True, exist_ok=True)
    for stale in args.out.glob("*.json"):
        stale.unlink()

    written = 0
    for path in sorted(args.formats.glob("*.docx")):
        if NOT_A_FORMAT.search(path.stem):
            print(f"  skipped {path.name}: not a report format")
            continue
        template = parse_format(path)
        if not template:
            continue
        (args.out / f"{template['template_id']}.json").write_text(
            json.dumps(template, indent=2, ensure_ascii=False), encoding="utf-8")
        written += 1
        rendering = ", ".join(f"{s['title']}[{s['render']}]" for s in template["sections"])
        print(f"  {template['template_id']:16} {rendering}")

    print(f"\n{written} authored format(s) -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
