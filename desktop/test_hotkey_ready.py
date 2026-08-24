r"""The hotkey must not do anything until the models are loaded.

The bug this pins down, from the log of 2026-08-24:

    14:53:36  desktop.keys: listening for Ctrl+Win
    14:53:49  desktop.app: busy; ignoring hotkey      <- and eight more
    ...
    14:54:00  desktop.refine: refiner ready
    14:54:01  desktop.audio: recording (device=1)
    14:54:01  desktop.app: no speech in 0.0s of audio; nothing to type

The hotkey is armed by the message loop roughly twenty seconds before the
models finish loading. `toggle()` runs on the hook thread and moved the state
machine immediately, while the worker thread was still blocked inside
`pipeline.warm()`. So the first press queued a "start", the second queued a
"stop", and the rest hit the WORKING branch and logged "busy". When warming
finished the queue drained in one go: the recording started and stopped inside
a quarter of a second, and the dictation the doctor had actually spoken was
never captured.

From the outside it looks exactly like a dead hotkey, which is what was
reported. Three things have to hold:

  a press before the models are ready must not queue a job
  it must not move the state machine either -- a half-advanced state is why
    the *next* press said "busy"
  the doctor must be told the app is still starting, or silence reads as broken

Run: venv\Scripts\python.exe -m desktop.test_hotkey_ready
"""

import queue
import sys
import threading
import types

_results: list[tuple[bool, str, str]] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    _results.append((bool(condition), name, detail))


# The real module pulls in sounddevice, faster-whisper, llama.cpp and Win32.
# None of that is needed to exercise a state transition, and importing it would
# make this a test of whether the machine has a GPU.
IDLE, RECORDING, WORKING = "idle", "recording", "busy"


class FakeTray:
    def __init__(self) -> None:
        self.balloons: list[tuple[str, str]] = []

    def notify(self, title: str, message: str) -> None:
        self.balloons.append((title, message))

    def set_state(self, state, tip=None) -> None:
        pass


class FakeHotkey:
    def label(self) -> str:
        return "Ctrl+Win"


def build():
    """An App with only the parts `toggle()` actually touches."""
    from desktop import app as app_module

    app = object.__new__(app_module.DictationApp)
    app.state = IDLE
    app.ready = False
    app._told_loading = 0.0
    app._lock = threading.Lock()
    app._jobs = queue.Queue()
    app._target = None
    app.tray = FakeTray()
    app.hotkey = FakeHotkey()
    return app, app_module


app, app_module = build()

# `capture_target()` is a Win32 call; the point here is the gate in front of it.
_captured = []
app_module.inject = types.SimpleNamespace(
    capture_target=lambda: (_captured.append(1) or "hwnd"))

# -- while the models are loading ---------------------------------------------

for _ in range(9):
    app.toggle()

check("a press before the models are ready queues no work",
      app._jobs.empty(), f"{app._jobs.qsize()} job(s) queued")

check("and leaves the state machine alone",
      app.state == IDLE,
      f"state is {app.state!r}; anything but idle is what made the next press "
      f"log 'busy' instead of recording")

check("the foreground window is not captured either",
      not _captured, "capture_target() is a Win32 round trip, not free")

check("the doctor is told the app is still starting",
      app.tray.balloons, "silence here reads as a dead hotkey")

check("nine impatient presses are not nine balloons",
      len(app.tray.balloons) == 1,
      f"{len(app.tray.balloons)} balloons for 9 presses")

said = " ".join(m for _t, m in app.tray.balloons).lower()
check("and told what to wait for",
      "loading" in said or "starting" in said, said[:80])

# -- once the models are up ---------------------------------------------------

app.ready = True
app.toggle()

check("the first press after loading starts a recording",
      app.state == RECORDING, f"state is {app.state!r}")
check("and queues exactly one start",
      app._jobs.qsize() == 1 and app._jobs.queue[0][0] == "start",
      f"queue: {list(app._jobs.queue)}")
check("capturing the window to insert into",
      _captured, "the target is needed before the dictation, not after")

app.toggle()
check("the second press stops it",
      app.state == WORKING, f"state is {app.state!r}")
check("and queues the stop",
      [k for k, _ in app._jobs.queue] == ["start", "stop"],
      f"queue: {[k for k, _ in app._jobs.queue]}")

# A press while a report is being built is still impatience, not a request for
# a second dictation -- that branch must survive the new gate above it.
before = app._jobs.qsize()
app.toggle()
check("a press while transcribing is still ignored",
      app.state == WORKING and app._jobs.qsize() == before,
      f"state {app.state!r}, {app._jobs.qsize() - before} job(s) added")

# -- the flag has to actually get set -----------------------------------------

import inspect

worker = inspect.getsource(app_module.DictationApp._run_worker)
warm_at = worker.index("refine.warm()")
armed_at = worker.index("self.ready = True")
check("the worker arms the hotkey only after warming",
      armed_at > warm_at,
      "arming before warm() finishes puts the race straight back")

try:
    failure = worker.index("except Exception")
    check("a model that fails to load leaves the hotkey disarmed",
          armed_at < failure,
          "recording into a model that never loaded is worse than refusing")
except ValueError:
    check("a model that fails to load leaves the hotkey disarmed", False,
          "no exception handler found in _run_worker")


if __name__ == "__main__":
    failures = [r for r in _results if not r[0]]
    for ok, name, detail in _results:
        if not ok:
            print(f"  FAIL  {name}\n        {detail}")
    print(f"\n{len(_results) - len(failures)}/{len(_results)} passed")
    sys.exit(1 if failures else 0)
