"""Run the radiology pipeline over a typed transcript.

The dictation half of this system is already proven; what is new is everything
that happens after the transcript exists. Typing the transcript tests that half
directly -- no microphone, no Whisper, no waiting to speak the same paragraph
for the twentieth time -- and makes a failure reproducible, which a spoken one
is not.

    server\\venv\\Scripts\\python.exe scripts\\report_from_text.py --demo
    server\\venv\\Scripts\\python.exe scripts\\report_from_text.py -t "HRCT chest shows..."
    server\\venv\\Scripts\\python.exe scripts\\report_from_text.py -f note.txt --study CT:CHEST
    server\\venv\\Scripts\\python.exe scripts\\report_from_text.py --demo --detect-only

--detect-only stops after choosing a template, which needs no LLM and runs
instantly. Use it to check the detector against a new examination before
spending a minute of CPU on the report.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

import config  # noqa: E402,F401  (parses server/.env into the environment)

from radiology import context, dicom_context, engine, registry  # noqa: E402

DEMOS = {
    "tb": ("HRCT of the chest shows multiple tree in bud nodules seen in the right upper lobe "
           "and bilateral lower lobes with associated bronchial wall thickening. Few cavitary "
           "lesions are seen in the right upper lobe. Findings are suggestive of active "
           "infective process, likely tuberculosis."),
    "spine": ("MRI of the lumbosacral spine shows a diffuse disc bulge at L4-L5 causing "
              "bilateral neural foraminal narrowing. There is a lesion in T4, sorry, T3 "
              "vertebral body measuring 1.2 cm. No canal stenosis is seen."),
    "brain": ("MRI brain shows a few T2 hyperintense foci in the periventricular white matter. "
              "The ventricular system is normal in size. No midline shift and no abnormal "
              "enhancement is seen."),
    "chest": ("X-ray chest PA view. Both lung fields are clear. The cardiac size is normal. "
              "No pleural effusion is seen."),
}

BOLD, DIM, RED, YELLOW, GREEN, RESET = (
    "\033[1m", "\033[2m", "\033[31m", "\033[33m", "\033[32m", "\033[0m"
)


def _study(spec: str | None) -> dict | None:
    """--study CT:CHEST, --study sample, or a path to a JSON context file."""
    if not spec:
        return None
    if spec == "sample":
        return dicom_context.SAMPLE
    path = Path(spec)
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    if ":" in spec:
        modality, body_part = spec.split(":", 1)
        return {"modality": modality.upper(), "body_part": body_part.upper(),
                "study_description": f"{modality.upper()} {body_part.upper()}"}
    raise SystemExit(f"cannot read --study {spec!r}")


def show_detection(detection: dict) -> None:
    mark = f"{YELLOW}? confirm{RESET}" if detection.get("needs_confirmation") else f"{GREEN}ok{RESET}"
    print(f"{BOLD}examination{RESET}  {detection.get('examination')}  [{mark}]")
    print(f"{BOLD}template{RESET}     {detection.get('template_id')}  "
          f"(confidence {detection.get('confidence')}, from {detection.get('source')})")
    if detection.get("reason"):
        print(f"{YELLOW}             {detection['reason']}{RESET}")
    for candidate in detection.get("candidates", [])[:3]:
        print(f"{DIM}   {candidate['score']:<6} {candidate['template_id']:<24} "
              f"{', '.join(candidate['evidence'][:4])}{RESET}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    source = ap.add_mutually_exclusive_group(required=True)
    source.add_argument("-t", "--transcript")
    source.add_argument("-f", "--file", type=Path)
    source.add_argument("--demo", nargs="?", const="tb", choices=sorted(DEMOS))
    ap.add_argument("--study", help='"CT:CHEST", "sample", or a path to a context JSON')
    ap.add_argument("--template", help="override the detected template id")
    ap.add_argument("--detect-only", action="store_true", help="stop after choosing a template")
    ap.add_argument("--json", action="store_true", help="print the draft as JSON")
    ap.add_argument("--list-templates", action="store_true")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format=f"{DIM}%(levelname)-7s %(name)s: %(message)s{RESET}",
    )

    if args.list_templates:
        for template in sorted(registry.templates().values(), key=lambda t: -t["exemplar_count"]):
            print(f"  {template['template_id']:28} {template['exemplar_count']:4} reports  "
                  f"{','.join(s['id'] for s in template['sections'])}")
        return 0

    if args.demo:
        transcript = DEMOS[args.demo]
    elif args.file:
        transcript = args.file.read_text(encoding="utf-8")
    else:
        transcript = args.transcript

    study = _study(args.study)

    print(f"\n{BOLD}DICTATION{RESET}\n{transcript.strip()}\n")

    if args.detect_only:
        show_detection(context.detect(transcript, study).as_dict())
        return 0

    draft = engine.generate(transcript, study=study, template_id=args.template)

    if args.json:
        print(json.dumps(draft.as_dict(), indent=2, ensure_ascii=False))
        return 0 if draft.ok else 1

    show_detection(draft.detection)
    print()

    if not draft.ok:
        print(f"{RED}{draft.reason}{RESET}")
        return 1

    print(f"{BOLD}DRAFT REPORT{RESET}  {DIM}({draft.template_name}, {draft.elapsed_s}s){RESET}")
    if draft.exemplar_source:
        print(f"{DIM}based on {draft.exemplar_source} from the report library{RESET}")
    print("-" * 72)
    for section in draft.section_order:
        text = draft.sections.get(section, "")
        title = draft.section_titles.get(section, section).upper()
        flag = f"  {YELLOW}(flagged){RESET}" if section in draft.flagged_sections else ""
        print(f"{BOLD}{title}{RESET}{flag}")
        if not text.strip():
            print(f"{DIM}(empty){RESET}")
        else:
            # Templated lines in amber. A standard line the doctor cannot tell
            # from their own words is one they cannot check.
            templated = {t.strip() for t in draft.templated_lines.get(section, [])}
            for line in text.strip().split("\n"):
                if line.strip() in templated:
                    print(f"{YELLOW}{line}{RESET}  {DIM}<- from template, not dictated{RESET}")
                else:
                    print(line)
        print()
    print("-" * 72)
    if any(draft.templated_lines.values()):
        n = sum(len(v) for v in draft.templated_lines.values())
        print(f"{YELLOW}{n} line(s) came from the department's standard wording, "
              f"not from your dictation.{RESET}")

    if draft.needs_review:
        print(f"{YELLOW}REVIEW REQUIRED{RESET}")
        for reason in draft.review_reasons:
            print(f"  - {reason}")
    else:
        print(f"{GREEN}No concerns raised. Every check passed.{RESET}")

    if draft.trace:
        print(f"\n{BOLD}TRACEABILITY{RESET}")
        for section, entries in draft.trace.items():
            for entry in entries:
                print(f"{DIM}  {section:<18} chars {entry['start']}-{entry['end']} "
                      f"({entry['match']})  <- {entry['source'][:56]}{RESET}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
