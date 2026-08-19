"""Tests for the translate path: two passes, and the original kept.

Whisper's translation quality is Whisper's business and is not tested here --
what is, is that the pipeline runs the right number of passes, keeps the
doctor's own words, and hands the English to everything downstream. Those are
the parts this repository is responsible for, and the parts that would silently
lose the original if they were wrong.

`stt` is stubbed rather than run: the point is the control flow, and a real
model would make the test need a Hindi speaker.

Run: venv\Scripts\python.exe -m desktop.test_translate
"""

import sys

from . import pipeline

_results: list[tuple[bool, str, str]] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    _results.append((bool(condition), name, detail))


class FakeSTT:
    """Stands in for stt.transcribe_final, recording how it was called."""

    def __init__(self, spoken_language="hi"):
        self.calls = []
        self.spoken_language = spoken_language

    def transcribe_final(self, audio, language=None, task="transcribe"):
        self.calls.append({"language": language, "task": task})
        if task == "translate":
            return self._result("Tab Paracetamol 500 mg twice a day.", "en")
        return self._result(
            "बुखार है, Tab Paracetamol 500 mg दिन में दो बार।", self.spoken_language)

    @staticmethod
    def _result(text, language):
        return {
            "text": text,
            "language": language,
            "language_probability": 0.97,
            "duration": 4.0,
            "no_speech_prob": 0.01,
            "words": [{"probability": 0.9}],
        }


def run_with(stub, **kwargs):
    real = pipeline.stt
    pipeline.stt = stub
    try:
        return pipeline.run(object(), **kwargs)
    finally:
        pipeline.stt = real


# --- translation off: one pass, nothing changed ---------------------------

stub = FakeSTT()
out = run_with(stub)
check("without translation the recording is decoded once", len(stub.calls) == 1,
      str(stub.calls))
check("the transcript is what was spoken", "बुखार" in out["raw_transcript"])
check("no original is carried when there was no translation",
      out["original_transcript"] is None)

# --- translation on, non-English speech ------------------------------------

stub = FakeSTT("hi")
out = run_with(stub, translate=True)
check("translation runs a second pass", len(stub.calls) == 2, str(stub.calls))
check("the first pass transcribes as spoken", stub.calls[0]["task"] == "transcribe")
check("the second pass asks for English", stub.calls[1]["task"] == "translate")
check("the second pass is told the source language", stub.calls[1]["language"] == "hi",
      str(stub.calls[1]))
check("the transcript handed downstream is the English",
      "Paracetamol" in out["raw_transcript"] and "बुखार" not in out["raw_transcript"],
      out["raw_transcript"])
check("the doctor's own words are kept", "बुखार" in (out["original_transcript"] or ""),
      str(out["original_transcript"]))
check("the language spoken is reported", out["spoken_language"] == "hi")
check("the transcript's own language is English", out["language"] == "en")

# --- translation on, English speech: no second pass ------------------------

stub = FakeSTT("en")
out = run_with(stub, translate=True)
check("English speech is not translated to English again", len(stub.calls) == 1,
      str(stub.calls))
check("no original is carried for English speech", out["original_transcript"] is None)

# Marathi and Gujarati travel the same path; the language code is passed
# through rather than being special-cased anywhere.
for code in ("mr", "gu", "bn", "ta"):
    stub = FakeSTT(code)
    out = run_with(stub, translate=True)
    check(f"{code} is translated and its original kept",
          len(stub.calls) == 2 and out["original_transcript"] and out["language"] == "en",
          str(stub.calls))


if __name__ == "__main__":
    failures = [r for r in _results if not r[0]]
    for ok, name, detail in _results:
        if not ok:
            print(f"  FAIL  {name}\n        {detail}")
    print(f"\n{len(_results) - len(failures)}/{len(_results)} passed")
    sys.exit(1 if failures else 0)
