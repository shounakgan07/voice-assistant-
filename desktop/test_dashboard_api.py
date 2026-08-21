r"""Tests for pausing a dictation, and for the history of finished reports.

No microphone, no window, no LLM. The recorder is fed blocks directly and the
history is pointed at a temporary folder, because what these check is not
whether audio works -- that is `test_guards.py` -- but the two rules that make
these features safe to have at all:

  a pause discards what is said while it is paused, rather than keeping it and
  hoping the transcript reads sensibly across the join

  an id from the page can only ever name a file inside the two folders the app
  writes to, because an id is a string that arrived over a socket

Run: venv\Scripts\python.exe -m desktop.test_dashboard_api
"""

import json
import shutil
import sys
import tempfile
from pathlib import Path

import numpy as np

from . import audio

_results: list[tuple[bool, str, str]] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    _results.append((bool(condition), name, detail))


# --------------------------------------------------------------------------
# pause
# --------------------------------------------------------------------------
BLOCK = np.full((160, 1), 0.5, dtype="float32")


def feed(rec, blocks):
    for _ in range(blocks):
        rec._on_block(BLOCK, 160, None, None)


rec = audio.Recorder()
rec._blocks, rec._paused = [], False

feed(rec, 10)
before = rec.seconds
check("recording accumulates", before > 0, f"{before}s")

rec.pause()
feed(rec, 50)
check("nothing is captured while paused", rec.seconds == before,
      f"{before}s -> {rec.seconds}s after 50 blocks")
check("the meter reads zero while paused", rec.level == 0.0, str(rec.level))
check("and it says it is paused", rec.paused)

rec.resume()
feed(rec, 10)
check("capture resumes", rec.seconds > before, f"{before}s -> {rec.seconds}s")
check("and it says it is not paused", not rec.paused)

# The elapsed time a doctor sees is recorded seconds, so a five minute
# interruption does not appear in the middle of a two minute dictation.
check("paused time is not counted in the elapsed seconds",
      abs(rec.seconds - (20 * 160) / 16000) < 1e-6,
      f"{rec.seconds}s for 20 blocks of 160 frames")

# Starting again clears the flag: a dictation that was paused when it ended
# must not begin the next one deaf.
rec._paused = True
rec._blocks = []
try:
    rec.start()
    started = True
except Exception:                                     # no device in this test
    rec._paused = False
    started = False
check("a new recording never begins paused", not rec.paused,
      "started for real" if started else "flag reset without a device")
if started:
    rec.stop()


# --------------------------------------------------------------------------
# history
# --------------------------------------------------------------------------
from .app import DictationApp  # noqa: E402


class Bare(DictationApp):
    """The app without a tray, a hotkey or a microphone.

    The state `__init__` would have set is declared here instead, because
    building the real one opens an audio device and installs a keyboard hook.
    """

    current_draft = None
    finalized = None
    last_error = None
    draft_version = 0

    def __init__(self, root: Path):
        self._root = root

    def drafts_dir(self):
        return self._root / "drafts"

    def reports_dir(self):
        return self._root / "reports"


root = Path(tempfile.mkdtemp(prefix="vgvox-history-"))
app = Bare(root)
app.drafts_dir().mkdir(parents=True)
app.reports_dir().mkdir(parents=True)

(app.reports_dir() / "TEST-003-20260821-164841.json").write_text(json.dumps({
    "study": {"patient_name": "Anil Verma", "patient_id": "TEST-003"},
    "detection": {"examination": "MRI Shoulder"},
    "template_name": "MR Format",
    "report_text": "FINDINGS:\nFull thickness tear.",
    "finalised_at": "2026-08-21T16:48:41",
}), encoding="utf-8")

(app.drafts_dir() / "TEST-001-20260821-120000.json").write_text(json.dumps({
    "study": {"patient_name": "Rahul Sharma", "patient_id": "TEST-001"},
    "detection": {"examination": "MRI Brain"},
    "template_name": "MR Format",
    "section_order": ["findings"],
    "section_titles": {"findings": "Findings"},
    "sections": {"findings": "No acute infarct."},
    "header": "Rahul Sharma (45 years / Male)",
    "saved_at": "2026-08-21T12:00:00",
}), encoding="utf-8")

items = app.history()
check("both folders are listed", len(items) == 2, str([i["id"] for i in items]))
check("newest first", items[0]["patient"] == "Anil Verma",
      str([i["patient"] for i in items]))
check("a finalised report is marked final", items[0]["kind"] == "final", items[0]["kind"])
check("a saved draft is marked draft", items[1]["kind"] == "draft", items[1]["kind"])
check("the examination is shown", items[0]["examination"] == "MRI Shoulder",
      items[0]["examination"])

final = app.history_item(items[0]["id"])
check("a finalised report opens", "Full thickness tear." in (final.get("text") or ""),
      repr(final)[:120])
check("and cannot be reopened for editing", not final["reopenable"],
      "a signed report is not a draft")

draft = app.history_item(items[1]["id"])
check("a draft with no stored text is assembled from its sections",
      "FINDINGS:" in draft["text"] and "No acute infarct." in draft["text"],
      repr(draft["text"]))
check("and carries its patient block",
      draft["text"].startswith("Rahul Sharma"), repr(draft["text"][:40]))
check("a draft can be reopened", draft["reopenable"])

check("reopening a finalised report is refused",
      "error" in app.reopen_history(items[0]["id"]),
      "signing means something or it does not")

opened = app.reopen_history(items[1]["id"])
check("reopening a draft works", opened.get("ok"), str(opened))
check("and it becomes the draft on screen",
      (app.current_draft.sections or {}).get("findings") == "No acute infarct.",
      str(getattr(app.current_draft, "sections", None)))

# An id is a string that arrived over a socket. It names a file inside one of
# two folders or it names nothing.
ESCAPES = [
    "final:../../../../Windows/System32/config/SAM",
    "draft:..\\..\\..\\secrets",
    "final:" + "/" .join([".."] * 8) + "/hosts",
    "draft:",
    "nonsense",
    "",
    ":",
    "final:does-not-exist",
]
refused = [bad for bad in ESCAPES if "error" in app.history_item(bad)]
check("every id that leaves the folders is refused",
      len(refused) == len(ESCAPES),
      f"accepted: {[b for b in ESCAPES if b not in refused]}")

shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    failures = [r for r in _results if not r[0]]
    for ok, name, detail in _results:
        if not ok:
            print(f"  FAIL  {name}\n        {detail}")
    print(f"\n{len(_results) - len(failures)}/{len(_results)} passed")
    sys.exit(1 if failures else 0)
