"""Tests for the things standing between a noisy room and a patient record.

These guards exist because of what was measured while building this, on this
machine, with this microphone:

  clean dictation                    confidence 0.850  no_speech 0.003
  dictation over a second voice      confidence 0.380  -> "Cephalon Automorphine, Metamorphine 500 mg"
  generated silence / noise          (empty transcript -- vad_filter removes it)

The middle row is the one that matters: words nobody said, shaped like drug
names, aimed at a corrector built to snap them onto real drugs. Confidence
catches it; loudness does not, since that recording was no quieter than the
clean one.

The filler-phrase list is insurance rather than an observed failure. Whisper is
documented to emit "Thank you." and subtitle credits for non-speech, and it does
so confidently enough that the confidence gate would pass them -- but with VAD
enabled nothing reached that path here.

Run: python -m desktop.test_guards
"""

from __future__ import annotations

import numpy as np

from . import pipeline
from .audio import is_silent
from .pipeline import is_hallucination, mean_confidence

_failures = []


def check(label: str, ok: bool) -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {label}")
    if not ok:
        _failures.append(label)


# -- known hallucinations ----------------------------------------------------

for phrase in ["Thank you.", "thank you", "Thanks for watching!", "Bye.", "You",
               "Subtitles by the Amara.org community", "  Okay.  ", "[Music]"]:
    check(f"rejects {phrase!r}", is_hallucination(phrase) is True)

check("rejects an empty transcript", is_hallucination("") is True)
check("rejects whitespace only", is_hallucination("   \n ") is True)

# -- real dictation survives -------------------------------------------------

REAL = [
    "Metformin 500 mg twice daily. Pantoprazole 40 mg once daily before breakfast.",
    "Patient complains of burning epigastric pain for two weeks.",
    "Tab Amoxicillin 500 mg TDS for five days.",
    # The phrase is only an artefact when it is the whole transcript. A note
    # that happens to end politely has to survive.
    "Review after one month. Thank you.",
    "अमॉक्सिसिलिन 500 mg",
]
for text in REAL:
    check(f"keeps {text[:44]!r}", is_hallucination(text) is False)

# A short clinical instruction must not be caught by the short-text rule.
check("keeps 'Stop metformin.'", is_hallucination("Stop metformin.") is False)
check("keeps 'Continue same.'", is_hallucination("Continue same.") is False)

# -- confidence --------------------------------------------------------------

check("no words is zero confidence", mean_confidence([]) == 0.0)
check(
    "confidence averages the words",
    abs(mean_confidence([{"probability": 0.8}, {"probability": 0.6}]) - 0.7) < 1e-9,
)
check(
    "the measured overlapping-speech case scores below the 0.45 gate",
    mean_confidence([{"probability": p} for p in (0.41, 0.36, 0.38, 0.36)]) < 0.45,
)
check(
    "the measured clean-dictation case scores above the 0.45 gate",
    mean_confidence([{"probability": p} for p in (0.96, 0.96, 0.369, 0.9, 0.94)]) > 0.45,
)

# -- silence -----------------------------------------------------------------

check("empty audio is silent", is_silent(np.zeros(0, dtype="float32")) is True)
check("digital silence is silent", is_silent(np.zeros(16000, dtype="float32")) is True)

rng = np.random.default_rng(0)
loud = (rng.standard_normal(16000) * 0.2).astype("float32")
check("loud audio is not silent", is_silent(loud) is False)
# The finding that motivated the confidence gate: a room is not silent, so the
# RMS check alone was never going to stop the hallucinations above.
quiet_room = (rng.standard_normal(16000) * 0.074).astype("float32")
check("a quiet room is NOT caught by the silence check", is_silent(quiet_room) is False)

# -- the contract between pipeline.run and app.py ----------------------------
#
# Every one of these keys is read by DictationApp._finish_recording. Adding a
# guard to app.py without threading its field through pipeline.run raised
# KeyError at the end of a real dictation -- after the doctor had spoken, which
# is the worst possible moment to discover it. A stub stands in for the model so
# this stays fast enough to run every time.

_stub = {
    "text": "Tab Metformin 500 mg BD",
    "language": "en",
    "language_probability": 0.99,
    "duration": 4.0,
    "no_speech_prob": 0.01,
    "words": [{"word": "Tab", "probability": 0.9}, {"word": "Metformin", "probability": 0.8}],
}
_real_transcribe = pipeline.stt.transcribe_final
pipeline.stt.transcribe_final = lambda audio, language=None: _stub
try:
    out = pipeline.run(np.zeros(16000, dtype="float32"))
finally:
    pipeline.stt.transcribe_final = _real_transcribe

for field in ("raw_transcript", "transcript", "language", "duration",
              "no_speech_prob", "confidence", "corrections", "needs_review", "words"):
    check(f"pipeline.run returns {field!r}", field in out)

check("confidence is computed from the words", abs(out["confidence"] - 0.85) < 1e-9)
check("the corrector ran", out["transcript"] == "Tab Metformin 500 mg BD")

print()
if _failures:
    raise SystemExit(f"{len(_failures)} failed: {', '.join(_failures)}")
print("all guard tests passed")
