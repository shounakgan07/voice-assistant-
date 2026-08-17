"""Chord tests, driven by synthetic hook events.

The chord rule is the one piece here that can fail silently and expensively: a
hotkey that fires on Ctrl+Win+Left starts a dictation every time the doctor
switches virtual desktop, and one that never fires looks like the tool is dead.
Neither shows up in a smoke test, so both are pinned here.

Run: python -m desktop.test_keys
"""

from __future__ import annotations

import ctypes

from .keys import ChordListener, ChordSpec
from .win32 import KBDLLHOOKSTRUCT, VK_LCONTROL, VK_LWIN, WM_KEYDOWN, WM_KEYUP

VK_LEFT = 0x25
VK_D = 0x44

_failures = []


def check(label: str, ok: bool) -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {label}")
    if not ok:
        _failures.append(label)


class Probe:
    """A listener wired to a counter instead of the dictation app."""

    def __init__(self, spec="ctrl+win"):
        self.fired = 0
        self.listener = ChordListener(ChordSpec(spec), self._fire)

    def _fire(self):
        self.fired += 1

    def key(self, vk: int, down: bool) -> bool:
        event = KBDLLHOOKSTRUCT(vkCode=vk, scanCode=0, flags=0, time=0, dwExtraInfo=0)
        return self.listener._handle(WM_KEYDOWN if down else WM_KEYUP, ctypes.addressof(event))


# -- the chord fires ---------------------------------------------------------

p = Probe()
p.key(VK_LCONTROL, True)
p.key(VK_LWIN, True)
check("chord does not fire while still held", p.fired == 0)
p.key(VK_LWIN, False)
check("Ctrl+Win fires on release", p.fired == 1)
p.key(VK_LCONTROL, False)
check("releasing the second key does not fire again", p.fired == 1)

# Reverse press order: Win first, then Ctrl.
p = Probe()
p.key(VK_LWIN, True)
p.key(VK_LCONTROL, True)
p.key(VK_LCONTROL, False)
check("Win+Ctrl fires regardless of press order", p.fired == 1)

# -- the chord does not fire -------------------------------------------------

p = Probe()
p.key(VK_LCONTROL, True)
p.key(VK_LWIN, True)
p.key(VK_LEFT, True)     # Ctrl+Win+Left -- switch virtual desktop
p.key(VK_LEFT, False)
p.key(VK_LWIN, False)
p.key(VK_LCONTROL, False)
check("Ctrl+Win+Left does not fire (virtual desktop)", p.fired == 0)

p = Probe()
p.key(VK_LCONTROL, True)
p.key(VK_LCONTROL, False)
check("Ctrl alone does not fire", p.fired == 0)

p = Probe()
p.key(VK_LWIN, True)
p.key(VK_LWIN, False)
check("Win alone does not fire", p.fired == 0)

p = Probe()
p.key(VK_LCONTROL, True)
p.key(VK_D, True)
p.key(VK_D, False)
p.key(VK_LCONTROL, False)
check("Ctrl+D does not fire", p.fired == 0)

# Auto-repeat while held must not stack up presses.
p = Probe()
p.key(VK_LCONTROL, True)
p.key(VK_LWIN, True)
for _ in range(5):
    p.key(VK_LWIN, True)
p.key(VK_LWIN, False)
check("auto-repeat fires once", p.fired == 1)

# Two dictations in a row.
p = Probe()
for _ in range(2):
    p.key(VK_LCONTROL, True)
    p.key(VK_LWIN, True)
    p.key(VK_LWIN, False)
    p.key(VK_LCONTROL, False)
check("consecutive presses each fire", p.fired == 2)

# -- a chord with a real key -------------------------------------------------

p = Probe("ctrl+alt+d")
p.key(VK_LCONTROL, True)
p.key(0xA4, True)        # left Alt
swallowed = p.key(VK_D, True)
check("Ctrl+Alt+D fires on the key press", p.fired == 1)
check("Ctrl+Alt+D swallows the letter", swallowed is True)
p.key(VK_D, False)
p.key(0xA4, False)
p.key(VK_LCONTROL, False)
check("releasing a key chord does not fire again", p.fired == 1)

p = Probe("ctrl+alt+d")
p.key(VK_LCONTROL, True)
p.key(VK_D, True)
check("Ctrl+D does not fire the Ctrl+Alt+D chord", p.fired == 0)

# -- parsing -----------------------------------------------------------------

try:
    ChordSpec("d")
    check("a bare letter is refused as a global hotkey", False)
except ValueError:
    check("a bare letter is refused as a global hotkey", True)

check("modifier-only chords are recognised", ChordSpec("ctrl+win").modifier_only is True)
check("key chords are not modifier-only", ChordSpec("ctrl+alt+d").modifier_only is False)
check("label reads back", ChordSpec("ctrl+win").label() == "Ctrl+Win")

print()
if _failures:
    raise SystemExit(f"{len(_failures)} failed: {', '.join(_failures)}")
print("all chord tests passed")
