"""Smoke tests for application startup and the HTTP surface.

These exist because of a real regression. Removing LLM_MODEL during the
provider refactor left a dangling reference in config.summary(), which is
called from the startup handler — so the server raised NameError and exited
before binding. Every unit test still passed, because none of them started the
app. A test that merely imports a module cannot catch that; the startup handler
has to actually run.

Run: venv\\Scripts\\python.exe test_app.py
"""

import sys
import warnings

warnings.filterwarnings("ignore")

from fastapi.testclient import TestClient  # noqa: E402

import config  # noqa: E402
import main  # noqa: E402

_results: list[tuple[bool, str, str]] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    _results.append((bool(condition), name, detail))


# TestClient as a context manager runs startup and shutdown; without it the
# lifespan handler never fires and this file would miss the bug it exists for.
with TestClient(main.app) as client:
    check("app starts without error", True)

    response = client.get("/health")
    check("GET /health is 200", response.status_code == 200, f"status={response.status_code}")

    health = response.json()
    check("health reports ok", health.get("status") == "ok", f"{health.get('status')}")

    for section in ("config", "stt", "corrector", "note_builder"):
        check(f"health includes {section}", section in health, f"keys={sorted(health)}")

    summary = health.get("config", {})
    check("config.summary() is serialisable", isinstance(summary, dict) and "llm" in summary,
          f"{summary}")
    check("llm summary names a backend", "backend" in summary.get("llm", {}),
          f"{summary.get('llm')}")

    # Empty input must be rejected rather than transcribed as silence.
    check("empty transcript rejected",
          client.post("/api/note", data={"transcript": "  ", "language": "en"}).status_code == 400)
    check("empty audio rejected",
          client.post("/api/transcribe", files={"audio": ("x.wav", b"")}).status_code == 400)

    # CORS: the configured origin is admitted.
    cors = client.get("/health", headers={"Origin": config.CORS_ORIGINS[0]})
    check("configured origin gets CORS header",
          "access-control-allow-origin" in {k.lower() for k in cors.headers},
          f"headers={dict(cors.headers)}")

    # A public origin must never be admitted, whatever the private-network
    # setting is — that regex covers RFC1918 and CGNAT only.
    evil = client.get("/health", headers={"Origin": "https://evil.example"})
    check("public origin gets no CORS header",
          "access-control-allow-origin" not in {k.lower() for k in evil.headers},
          f"headers={dict(evil.headers)}")


# --------------------------------------------------------------------------
# Device resolution
#
# The same .env has to work on the GPU box it was written for and on a
# colleague's laptop with no CUDA at all. These exercise both halves of that
# without needing either machine: the probe is stubbed, because the real one
# reports whatever card is in the machine running the suite.
# --------------------------------------------------------------------------

import types  # noqa: E402

_real_ct = sys.modules.get("ctranslate2")


def _with_cuda_count(count: int) -> str:
    """Resolve "auto" as though the machine had `count` CUDA devices."""
    stub = types.ModuleType("ctranslate2")
    stub.get_cuda_device_count = lambda: count
    sys.modules["ctranslate2"] = stub
    try:
        return config._resolve_device("auto")
    finally:
        if _real_ct is not None:
            sys.modules["ctranslate2"] = _real_ct
        else:
            del sys.modules["ctranslate2"]


check("auto picks cuda when a device is present", _with_cuda_count(1) == "cuda",
      f"got {_with_cuda_count(1)}")
check("auto picks cpu when none is present", _with_cuda_count(0) == "cpu",
      f"got {_with_cuda_count(0)}")

# An explicit device is never overridden — auto-detection is a default, not a
# policy. A developer forcing cpu on a GPU box must get cpu.
check("explicit cpu is respected", config._resolve_device("cpu") == "cpu")
check("explicit cuda is respected", config._resolve_device("cuda") == "cuda")


def _without_ctranslate2() -> str:
    """ctranslate2 missing entirely — the probe must not take the server down."""
    sys.modules["ctranslate2"] = None  # import raises ImportError
    try:
        return config._resolve_device("auto")
    finally:
        if _real_ct is not None:
            sys.modules["ctranslate2"] = _real_ct
        else:
            del sys.modules["ctranslate2"]


check("auto degrades to cpu when ctranslate2 is unavailable",
      _without_ctranslate2() == "cpu", f"got {_without_ctranslate2()}")

# Whatever the device resolved to, the compute type must be one it can run.
# This is the pairing that used to fail at model construction.
import ctranslate2 as _ct  # noqa: E402

for _dev, _ctype in (
    (config.WHISPER_DEVICE, config.WHISPER_COMPUTE_TYPE),
    (config.DRAFT_DEVICE, config.DRAFT_COMPUTE_TYPE),
):
    check(f"{_ctype} is supported on {_dev}",
          _ctype in _ct.get_supported_compute_types(_dev),
          f"supported={sorted(_ct.get_supported_compute_types(_dev))}")


if __name__ == "__main__":
    failures = [r for r in _results if not r[0]]
    for ok, name, detail in _results:
        if not ok:
            print(f"  FAIL  {name}\n        {detail}")
    print(f"\n{len(_results) - len(failures)}/{len(_results)} passed")
    sys.exit(1 if failures else 0)
