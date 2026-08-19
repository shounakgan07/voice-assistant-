"""Loads the mined templates and the exemplar index from disk.

Templates are data, not code: a department adds a report format by dropping a
JSON file into `templates/`, and nothing here or in the pipeline changes. That
is a requirement rather than a preference -- the people who know what a report
should contain are radiologists, and asking them to edit a Python file to add a
section is asking them not to.

Both files are loaded once and cached. The exemplar index is ~600 reports and
under two megabytes, which is small enough to hold and far cheaper than a
lookup per dictation.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from pathlib import Path

log = logging.getLogger(__name__)

DATA_DIR = Path(__file__).resolve().parent
TEMPLATE_DIR = DATA_DIR / "templates"
# Formats the department authored, as opposed to the ones mined from what
# they have already written. Kept apart because `mine_reports.py` deletes
# and rewrites templates/ on every run, and because an authored format is
# an instruction rather than a description -- when the doctor names one, it
# wins outright.
FORMAT_DIR = DATA_DIR / "formats"
EXEMPLAR_FILE = DATA_DIR / "data" / "exemplars.json"

_lock = threading.Lock()
_templates: dict[str, dict] | None = None
_formats: dict[str, dict] | None = None
_exemplars: list[dict] | None = None


class TemplateError(RuntimeError):
    """A template file is missing or malformed."""


REQUIRED_KEYS = ("template_id", "name", "modality", "body_part", "sections")


def _validate(template: dict, source: Path) -> None:
    missing = [k for k in REQUIRED_KEYS if k not in template]
    if missing:
        raise TemplateError(f"{source.name}: missing {', '.join(missing)}")
    if not template["sections"]:
        raise TemplateError(f"{source.name}: no sections")
    if not isinstance(template.get("modality"), str):
        raise TemplateError(f"{source.name}: modality must be a string")
    for section in template["sections"]:
        if "id" not in section or "title" not in section:
            raise TemplateError(f"{source.name}: a section is missing id or title")


def templates() -> dict[str, dict]:
    global _templates
    with _lock:
        if _templates is None:
            loaded: dict[str, dict] = {}
            for path in sorted(TEMPLATE_DIR.glob("*.json")):
                try:
                    template = json.loads(path.read_text(encoding="utf-8"))
                    _validate(template, path)
                except (json.JSONDecodeError, TemplateError) as exc:
                    # One unreadable template must not take the others down. A
                    # department mid-edit on one format should still be able to
                    # report on every other.
                    log.error("skipping template %s: %s", path.name, exc)
                    continue
                loaded[template["template_id"]] = template
            _templates = loaded
            log.info("loaded %d radiology templates", len(loaded))
    return _templates


def formats() -> dict[str, dict]:
    """The authored formats, keyed by modality."""
    global _formats
    with _lock:
        if _formats is None:
            loaded: dict[str, dict] = {}
            for path in sorted(FORMAT_DIR.glob("*.json")) if FORMAT_DIR.exists() else []:
                try:
                    template = json.loads(path.read_text(encoding="utf-8"))
                    _validate(template, path)
                except (json.JSONDecodeError, TemplateError) as exc:
                    log.error("skipping format %s: %s", path.name, exc)
                    continue
                loaded[template["modality"]] = template
            _formats = loaded
            if loaded:
                log.info("loaded %d authored format(s): %s",
                         len(loaded), ", ".join(sorted(loaded)))
    return _formats


def authored_for(modality: str | None) -> dict | None:
    """The authored format for a modality, if the department wrote one."""
    return formats().get(modality) if modality else None


def get(template_id: str) -> dict | None:
    for template in formats().values():
        if template["template_id"] == template_id:
            return template
    return templates().get(template_id)


def exemplars() -> list[dict]:
    global _exemplars
    with _lock:
        if _exemplars is None:
            if not EXEMPLAR_FILE.exists():
                log.warning("no exemplar index at %s; reports will be generated "
                            "without house-style examples", EXEMPLAR_FILE)
                _exemplars = []
            else:
                data = json.loads(EXEMPLAR_FILE.read_text(encoding="utf-8"))
                _exemplars = data.get("exemplars", [])
                log.info("loaded %d report exemplars", len(_exemplars))
    return _exemplars


# --- exemplar retrieval -----------------------------------------------------
#
# The corpus is filed by pathology -- koch, ARDS, budd chiari -- so the closest
# exemplar to a dictation about tree-in-bud nodules is the department's own
# tuberculosis report, and its phrasing is what the doctor expects to read
# back. Matching is bag-of-words overlap against the exemplar's findings, with
# no embedding model involved: the vocabulary is small, shared and technical,
# which is the case where term overlap does well and an embedding buys little
# for a model load and a second of latency.

_WORD = re.compile(r"[a-z]{4,}")

# Words that appear in nearly every report of a modality carry no signal about
# *which* report is closest, and leaving them in makes every exemplar look
# equally good.
_STOP = {
    "seen", "noted", "normal", "appears", "appear", "study", "reveals", "with",
    "there", "this", "that", "which", "from", "were", "have", "been", "also",
    "evidence", "significant", "abnormality", "within", "shows", "show", "left",
    "right", "bilateral", "mild", "size", "shape", "region", "areas", "area",
}


def _terms(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if w not in _STOP}


def find_exemplars(transcript: str, template_id: str, limit: int = 2) -> list[dict]:
    """The closest filed reports for this examination, best first.

    Restricted to the template's own examination: a well-written MRI brain
    report is not a useful model for a chest radiograph however similar the
    wording, and crossing examinations is how a template's own conventions get
    diluted.
    """
    wanted = _terms(transcript)
    if not wanted:
        return []

    scored = []
    for exemplar in exemplars():
        if exemplar.get("template_id") != template_id:
            continue
        sections = exemplar.get("sections", {})
        haystack = " ".join(
            sections.get(k, "") for k in ("findings", "impression", "findings_and_impression")
        )
        terms = _terms(haystack)
        if not terms:
            continue
        overlap = len(wanted & terms)
        if not overlap:
            continue
        # Normalised by the exemplar's own length so a long report does not win
        # simply by containing more words than a short one.
        scored.append((overlap / (len(terms) ** 0.5), exemplar))

    scored.sort(key=lambda pair: -pair[0])
    return [exemplar for _, exemplar in scored[:limit]]


_boilerplate: set[str] | None = None


def stem(word: str) -> str:
    """Crude singularisation, so "nodule" and "nodules" compare equal.

    Enough for the one job it has: deciding whether a word in a generated
    report was also in the dictation. A stemmer that got "lesion"/"lesions"
    wrong would flag the model for correctly inflecting the doctor's own word.
    """
    word = word.lower()
    for suffix in ("ies", "es", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            return word[: -len(suffix)] + ("y" if suffix == "ies" else "")
    return word


def boilerplate_words(threshold: float = 0.15) -> set[str]:
    """Words so common across the department's reports that they say nothing.

    Derived from the corpus rather than listed by hand, because which words are
    filler is a fact about how this department writes. "Noted", "appears" and
    "unremarkable" are in a sixth of all reports and carry no information about
    a particular patient; "expectoration" is in a handful and carries a
    symptom. A hand-written stoplist would have to be maintained per
    department and would be wrong for the next one.
    """
    global _boilerplate
    # Loaded before the lock is taken, not inside it: `exemplars()` takes the
    # same lock, and it is not reentrant.
    documents = exemplars()
    with _lock:
        if _boilerplate is None:
            frequency: dict[str, int] = {}
            for exemplar in documents:
                text = " ".join(exemplar.get("sections", {}).values())
                for word in {stem(w) for w in re.findall(r"[a-z]{4,}", text.lower())}:
                    frequency[word] = frequency.get(word, 0) + 1
            total = len(documents) or 1
            _boilerplate = {w for w, n in frequency.items() if n / total >= threshold}
            log.info("%d house-style words treated as carrying no clinical content",
                     len(_boilerplate))
    return _boilerplate


def choices() -> list[tuple[str, str]]:
    """Every template as (id, name), for a doctor to pick from.

    Ordered by how many of the department's reports back each one, so the
    formats in daily use are at the top of the list rather than alphabetically
    scattered among the rare ones.
    """
    return [
        (t["template_id"], t["name"])
        for t in sorted(templates().values(),
                        key=lambda t: (-t.get("exemplar_count", 0), t["name"]))
    ]


def closest_report(transcript: str, limit: int = 5) -> list[tuple[float, dict]]:
    """The most similar filed reports in the whole archive, best first.

    `find_exemplars` searches inside one template because it is choosing
    wording for an examination already identified. This searches across all of
    them, to identify the examination in the first place.

    It is what lets a dictation that never names a modality still find its
    format. The archive is filed by pathology -- koch, ARDS, budd chiari,
    Subdural Hemorrhage -- so a description of a disease lands on the report
    the department wrote for that disease, and that report knows which scan it
    was. The department's own practice answers the question, rather than a rule
    someone wrote down about which scan suits which disease: on this corpus,
    acute intracranial haemorrhage is filed under CT and only chronic germinal
    matrix haemorrhage under MR, which is the correct answer and not the one a
    naive rule would give.
    """
    wanted = _terms(transcript)
    if not wanted:
        return []

    scored = []
    for exemplar in exemplars():
        sections = exemplar.get("sections", {})
        haystack = " ".join([
            exemplar.get("title") or "",
            exemplar.get("source", "").replace("_", " "),
            sections.get("clinical_profile", ""),
            sections.get("findings", ""),
            sections.get("impression", ""),
            sections.get("findings_and_impression", ""),
        ])
        terms = _terms(haystack)
        if not terms:
            continue
        overlap = len(wanted & terms)
        if overlap < 2:
            continue
        scored.append((overlap / (len(terms) ** 0.5), exemplar))

    scored.sort(key=lambda pair: -pair[0])
    return scored[:limit]


def health() -> dict:
    return {
        "templates": len(templates()),
        "formats": len(formats()),
        "exemplars": len(exemplars()),
        "template_dir": str(TEMPLATE_DIR),
    }
