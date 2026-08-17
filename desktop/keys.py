"""The global hotkey, as a low-level keyboard hook.

Why a hook and not RegisterHotKey: RegisterHotKey cannot express a chord made
only of modifiers. It takes a modifier mask *plus* a virtual key, so `Ctrl+Win`
-- the chord the web app uses -- is simply not registrable. A WH_KEYBOARD_LL
hook sees every key and can decide for itself.

The hook is passive. It never swallows Ctrl or Win, because both belong to
Windows and to every other application; suppressing them to claim a shortcut
would break the OS in exchange for a convenience.

**Firing on a clean release.** A modifier-only chord has an obvious failure:
`Ctrl+Win` is the prefix of Windows' own virtual-desktop shortcuts, so firing
the moment both keys are down would start a dictation every time the doctor
pressed Ctrl+Win+Left. Instead the chord fires on *release*, and only if no
other key was pressed while it was held. Ctrl+Win+Left is therefore ignored,
and Ctrl+Win on its own is not.
"""

from __future__ import annotations

import ctypes
import logging
from ctypes import wintypes

from .win32 import (
    HOOKPROC,
    KBDLLHOOKSTRUCT,
    VK_LCONTROL,
    VK_LWIN,
    VK_MENU,
    VK_RCONTROL,
    VK_RWIN,
    VK_SHIFT,
    WH_KEYBOARD_LL,
    WM_KEYDOWN,
    WM_KEYUP,
    WM_SYSKEYDOWN,
    WM_SYSKEYUP,
    kernel32,
    user32,
)

log = logging.getLogger("desktop.keys")

# Left and right halves are folded together: nobody means "the left Ctrl".
_MODIFIER_VKS = {
    "ctrl": {VK_LCONTROL, VK_RCONTROL, 0x11},
    "win": {VK_LWIN, VK_RWIN},
    "alt": {VK_MENU, 0xA4, 0xA5},
    "shift": {VK_SHIFT, 0xA0, 0xA1},
}

_DOWN = {WM_KEYDOWN, WM_SYSKEYDOWN}
_UP = {WM_KEYUP, WM_SYSKEYUP}


class ChordSpec:
    """A parsed hotkey, e.g. "ctrl+win" or "ctrl+alt+d"."""

    def __init__(self, text: str):
        self.text = text
        parts = [p.strip().lower() for p in text.split("+") if p.strip()]
        if not parts:
            raise ValueError(f"empty hotkey: {text!r}")

        self.modifiers: list[str] = []
        self.key_vk: int | None = None
        for part in parts:
            if part in _MODIFIER_VKS:
                self.modifiers.append(part)
            elif len(part) == 1 and part.isalnum():
                self.key_vk = ord(part.upper())
            else:
                raise ValueError(f"unrecognised key {part!r} in hotkey {text!r}")

        if not self.modifiers:
            # A bare letter as a global hotkey would capture that letter
            # everywhere in Windows. Refuse rather than ship a keyboard that
            # eats one character.
            raise ValueError(f"hotkey {text!r} needs at least one modifier")

    @property
    def modifier_only(self) -> bool:
        return self.key_vk is None

    def label(self) -> str:
        pretty = {"ctrl": "Ctrl", "win": "Win", "alt": "Alt", "shift": "Shift"}
        parts = [pretty[m] for m in self.modifiers]
        if self.key_vk is not None:
            parts.append(chr(self.key_vk))
        return "+".join(parts)


class ChordListener:
    """Watches the keyboard for one chord and calls `on_fire` when it lands.

    `on_fire` runs on the hook thread, which Windows will unhook if it blocks --
    LowLevelHooksTimeout is 300 ms by default. It must do nothing but hand the
    event to another thread.
    """

    def __init__(self, spec: ChordSpec, on_fire):
        self.spec = spec
        self.on_fire = on_fire
        self._hook = None
        self._held: set[int] = set()
        self._armed = False      # every modifier of the chord is down
        self._polluted = False   # something else was pressed while armed
        # Kept as an attribute so the trampoline is not garbage collected while
        # Windows still holds a pointer to it.
        self._proc = HOOKPROC(self._callback)

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        self._hook = user32.SetWindowsHookExW(
            WH_KEYBOARD_LL, self._proc, kernel32.GetModuleHandleW(None), 0
        )
        if not self._hook:
            raise ctypes.WinError(ctypes.get_last_error())
        log.info("listening for %s", self.spec.label())

    def stop(self) -> None:
        if self._hook:
            user32.UnhookWindowsHookEx(self._hook)
            self._hook = None

    # -- the hook ----------------------------------------------------------

    def _is_modifier_of(self, vk: int) -> str | None:
        for name in self.spec.modifiers:
            if vk in _MODIFIER_VKS[name]:
                return name
        return None

    def _all_modifiers_held(self) -> bool:
        return all(
            any(vk in self._held for vk in _MODIFIER_VKS[name])
            for name in self.spec.modifiers
        )

    def _callback(self, code, wparam, lparam):
        suppress = False
        try:
            if code >= 0:
                suppress = self._handle(wparam, lparam)
        except Exception:  # pragma: no cover - a raise here would kill the hook
            log.exception("keyboard hook error")
        if suppress:
            return 1
        return user32.CallNextHookEx(None, code, wparam, lparam)

    def _handle(self, wparam, lparam) -> bool:
        event = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
        vk = event.vkCode
        message = wparam

        if message in _DOWN:
            was_new = vk not in self._held
            self._held.add(vk)

            if self._is_modifier_of(vk):
                if self._all_modifiers_held():
                    if not self._armed:
                        self._armed = True
                        self._polluted = False
                return False

            # Some other key went down. For a modifier-only chord that
            # disqualifies this press -- it is Ctrl+Win+Left, not Ctrl+Win.
            if self._armed:
                if self.spec.modifier_only:
                    self._polluted = True
                elif vk == self.spec.key_vk and was_new:
                    self._fire()
                    # Swallow the key itself so the shortcut does not also type
                    # a letter into whatever has focus.
                    return True
            return False

        if message in _UP:
            self._held.discard(vk)
            if self._is_modifier_of(vk) and self._armed:
                # The chord is over the moment either half lifts.
                fired_clean = self.spec.modifier_only and not self._polluted
                self._armed = False
                self._polluted = False
                if fired_clean:
                    self._fire()
        return False

    def _fire(self) -> None:
        try:
            self.on_fire()
        except Exception:  # pragma: no cover
            log.exception("hotkey handler error")
