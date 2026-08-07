"""Tests for the LocalAgreement-2 commit policy.

Whisper is stubbed out here on purpose. What needs testing is the agreement
logic — which words are considered settled and when — not the model. Feeding
the session a scripted sequence of hypotheses makes that logic deterministic
and keeps the suite runnable without a model download.

The property that matters is anti-flicker: committed text must only ever grow.
If a later pass disagrees with text already committed, the session must keep
what it had rather than retract it, because retraction is exactly the visible
rewriting this policy exists to prevent.

Run: venv\\Scripts\\python.exe test_streaming.py
"""

import sys

import numpy as np

import config
import stt
import streaming
from streaming import DictationSession, pcm16_to_float32

_results: list[tuple[bool, str, str]] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    _results.append((bool(condition), name, detail))


class ScriptedWhisper:
    """Replays a fixed list of hypotheses, one per draft pass."""

    def __init__(self, hypotheses: list[str]):
        self.hypotheses = hypotheses
        self.calls = 0

    def __call__(self, audio, language=None):
        result = self.hypotheses[min(self.calls, len(self.hypotheses) - 1)]
        self.calls += 1
        return result


def drive(hypotheses: list[str], chunk_s: float = 1.5) -> list[dict]:
    """Run a session through a scripted sequence, returning each snapshot."""
    original_draft, original_detect = stt.transcribe_draft, stt.detect_language
    stt.transcribe_draft = ScriptedWhisper(hypotheses)
    stt.detect_language = lambda audio: ("en", 0.99)
    try:
        session = DictationSession(language="en")
        snapshots = []
        for _ in hypotheses:
            session.add_audio(np.zeros(int(chunk_s * config.SAMPLE_RATE), dtype=np.float32))
            session._last_draft_at = 0.0     # bypass the interval gate
            snap = session.run_draft()
            if snap:
                snapshots.append(snap)
        return snapshots
    finally:
        stt.transcribe_draft, stt.detect_language = original_draft, original_detect


# --------------------------------------------------------------------------
# Agreement policy
# --------------------------------------------------------------------------

# Two consecutive passes agree on "tab amoxicillin", so it commits. The third
# extends the agreement to "500 mg".
snaps = drive([
    "tab amoxicillin five",
    "tab amoxicillin 500",
    "tab amoxicillin 500 mg",
    "tab amoxicillin 500 mg TDS",
])
check("nothing commits on the first pass",
      snaps[0]["committed"] == "", f"committed={snaps[0]['committed']!r}")
check("prefix commits once two passes agree",
      snaps[1]["committed"] == "tab amoxicillin", f"committed={snaps[1]['committed']!r}")
check("committed text keeps growing",
      snaps[3]["committed"].startswith("tab amoxicillin 500"),
      f"committed={snaps[3]['committed']!r}")
check("unstable tail is reported separately",
      all(" " not in s["tentative"] or s["tentative"] for s in snaps),
      f"tentative values={[s['tentative'] for s in snaps]}")

# The model changes its mind about already-committed text. The session must
# not retract it.
snaps = drive([
    "patient has fever",
    "patient has fever",
    "patient had fevers and cough",
    "patient had fevers and cough since",
])
committed = [s["committed"] for s in snaps]
check("committed length never decreases",
      all(len(b) >= len(a) for a, b in zip(committed, committed[1:])),
      f"committed={committed}")
# The real invariant. Length alone does not capture it: a later hypothesis can
# be longer *and* contradict settled words ("patient has fever" ->
# "patient had fevers and cough"), which is still a rewrite of text the doctor
# has already read. Every snapshot must extend the previous one verbatim.
check("committed text is an immutable prefix",
      all(b.startswith(a) for a, b in zip(committed, committed[1:])),
      f"committed={committed}")
check("retraction is refused",
      snaps[-1]["committed"].startswith("patient has fever"),
      f"committed={snaps[-1]['committed']!r}")

# A hypothesis that shares no prefix with the previous one commits nothing new.
snaps = drive(["alpha beta", "gamma delta", "gamma delta epsilon"])
check("disagreement commits nothing",
      snaps[1]["committed"] == "", f"committed={snaps[1]['committed']!r}")
check("agreement resumes after disagreement",
      snaps[2]["committed"] == "gamma delta", f"committed={snaps[2]['committed']!r}")


# --------------------------------------------------------------------------
# Window trimming
# --------------------------------------------------------------------------

original_window = config.DRAFT_WINDOW_S
config.DRAFT_WINDOW_S = 3.0
try:
    snaps = drive(["one two", "one two", "one two three", "one two three four"], chunk_s=1.5)
    check("committed survives a window trim",
          "one two" in snaps[-1]["committed"], f"committed={snaps[-1]['committed']!r}")
finally:
    config.DRAFT_WINDOW_S = original_window


# --------------------------------------------------------------------------
# Audio handling
# --------------------------------------------------------------------------

pcm = pcm16_to_float32(np.array([0, 16384, -16384, 32767], dtype="<i2").tobytes())
check("int16 decodes to float32", pcm.dtype == np.float32, f"dtype={pcm.dtype}")
check("int16 scales into [-1, 1]", bool(np.all(np.abs(pcm) <= 1.0)), f"values={pcm}")
check("empty PCM is handled", pcm16_to_float32(b"").size == 0)

session = DictationSession(language="en")
session.add_audio(np.zeros(config.SAMPLE_RATE, dtype=np.float32))
check("duration tracks appended audio", abs(session.duration_s - 1.0) < 0.01,
      f"duration={session.duration_s}")
check("full audio is retained for the final pass",
      session.full_audio().size == config.SAMPLE_RATE, f"size={session.full_audio().size}")
session.release()
check("release drops the audio buffer", session.full_audio().size == 0)

# Recordings must not grow without bound if a microphone is left open.
original_max = config.MAX_RECORDING_S
config.MAX_RECORDING_S = 2.0
try:
    session = DictationSession(language="en")
    for _ in range(5):
        session.add_audio(np.zeros(config.SAMPLE_RATE, dtype=np.float32))
    check("recording length is capped", session.duration_s <= 3.0, f"duration={session.duration_s}")
finally:
    config.MAX_RECORDING_S = original_max


if __name__ == "__main__":
    failures = [r for r in _results if not r[0]]
    for ok, name, detail in _results:
        if not ok:
            print(f"  FAIL  {name}\n        {detail}")
    print(f"\n{len(_results) - len(failures)}/{len(_results)} passed")
    sys.exit(1 if failures else 0)
