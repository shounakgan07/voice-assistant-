"""Getting the transcript into whatever had focus.

Two problems have to be solved together.

**Focus moves.** The doctor presses the hotkey while their cursor is in the EMR
field, but by the time a transcript exists the foreground window may be
something else -- and if the review window was shown, it certainly is. So the
target window is captured when recording *starts* and restored before insertion.

**Synthetic keystrokes are not reliable enough for a dose.** The obvious
implementation types the text with SendInput and KEYEVENTF_UNICODE, which has
the appealing property of leaving the clipboard alone. Measured against
Notepad, it mangles: characters drop, others repeat, and in one run
`Metformin 500 mg` arrived as `Metformin 000 mg`. A tool that silently changes
a dose is the exact failure this codebase exists to prevent, so typing is not
the default. It is kept behind DESKTOP_INSERT=type for a target that refuses
paste, with that caveat attached.

Paste is therefore how text is inserted, and the clipboard is put back
afterwards -- the clipboard belongs to the doctor, and a dictation tool that
quietly eats what they had copied mid-consultation has no business doing so.
"""

from __future__ import annotations

import ctypes
import logging
import time
from ctypes import wintypes

from .win32 import (
    INPUT,
    INPUT_KEYBOARD,
    KEYEVENTF_KEYUP,
    KEYEVENTF_UNICODE,
    SW_RESTORE,
    foreground_title,
    kernel32,
    user32,
)

log = logging.getLogger("desktop.inject")

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

VK_CONTROL, VK_V = 0x11, 0x56

# How long the target is given to read the clipboard before the doctor's own
# contents go back. Applications read on their own schedule, and restoring
# underneath a paste that has not happened yet inserts the wrong text.
_PASTE_SETTLE = 0.35

user32.OpenClipboard.argtypes = [wintypes.HWND]
user32.OpenClipboard.restype = wintypes.BOOL
user32.CloseClipboard.restype = wintypes.BOOL
user32.EmptyClipboard.restype = wintypes.BOOL
user32.GetClipboardData.argtypes = [wintypes.UINT]
user32.GetClipboardData.restype = wintypes.HANDLE
user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
user32.SetClipboardData.restype = wintypes.HANDLE
user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
user32.IsClipboardFormatAvailable.restype = wintypes.BOOL

kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
kernel32.GlobalLock.argtypes = [wintypes.HANDLE]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalUnlock.argtypes = [wintypes.HANDLE]
kernel32.GlobalUnlock.restype = wintypes.BOOL


# --------------------------------------------------------------------------
# The target window
# --------------------------------------------------------------------------

def capture_target():
    """The window a dictation is aimed at. Called when recording starts.

    Kept to a single non-blocking call. This runs inside the keyboard hook
    callback, where anything slow gets the hook dropped by Windows -- reading
    the window's title, in particular, is a SendMessage into another process
    and belongs on the worker thread.
    """
    return user32.GetForegroundWindow()


def restore_target(hwnd) -> bool:
    """Put `hwnd` back in the foreground so the paste lands in it.

    SetForegroundWindow refuses callers that are not already the foreground
    process, which this tool is not -- it has no visible window at all. The
    documented way through is to attach to the target's input queue first, at
    which point Windows treats the two threads as one for focus purposes.
    """
    if not hwnd:
        return False
    if user32.GetForegroundWindow() == hwnd:
        return True

    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)

    current = user32.GetForegroundWindow()
    target_thread = user32.GetWindowThreadProcessId(hwnd, None)
    current_thread = user32.GetWindowThreadProcessId(current, None) if current else 0
    this_thread = kernel32.GetCurrentThreadId()

    attached = []
    for other in {current_thread, target_thread}:
        if other and other != this_thread and user32.AttachThreadInput(this_thread, other, True):
            attached.append(other)
    try:
        user32.SetForegroundWindow(hwnd)
    finally:
        for other in attached:
            user32.AttachThreadInput(this_thread, other, False)

    ok = user32.GetForegroundWindow() == hwnd
    if not ok:
        log.warning("could not restore focus to %r", foreground_title(hwnd))
    return ok


# --------------------------------------------------------------------------
# Keys
# --------------------------------------------------------------------------

def _key(vk: int = 0, scan: int = 0, flags: int = 0) -> INPUT:
    item = INPUT()
    item.type = INPUT_KEYBOARD
    item.ki.wVk = vk
    item.ki.wScan = scan
    item.ki.dwFlags = flags
    item.ki.time = 0
    item.ki.dwExtraInfo = 0
    return item


def _send(events: list[INPUT]) -> None:
    array = (INPUT * len(events))(*events)
    sent = user32.SendInput(len(events), array, ctypes.sizeof(INPUT))
    if sent != len(events):
        raise ctypes.WinError(ctypes.get_last_error())


def _press(*vks: int) -> None:
    """Press a chord and release it in reverse order."""
    _send([_key(vk=v) for v in vks] + [_key(vk=v, flags=KEYEVENTF_KEYUP) for v in reversed(vks)])


# --------------------------------------------------------------------------
# Clipboard
# --------------------------------------------------------------------------

def _open_clipboard(attempts: int = 10) -> bool:
    """The clipboard is a single global lock; another app may hold it briefly."""
    for _ in range(attempts):
        if user32.OpenClipboard(None):
            return True
        time.sleep(0.02)
    return False


def _clipboard_get() -> str | None:
    """Current clipboard text, or None if it holds something else (or nothing).

    None is meaningful: it means there is nothing this module knows how to put
    back, which the caller reports rather than papering over.
    """
    if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
        return None
    if not _open_clipboard():
        return None
    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return None
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            return None
        try:
            return ctypes.c_wchar_p(pointer).value or ""
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def _clipboard_set(text: str) -> bool:
    buffer = ctypes.create_unicode_buffer(text)
    size = ctypes.sizeof(buffer)

    handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, size)
    if not handle:
        return False
    pointer = kernel32.GlobalLock(handle)
    if not pointer:
        return False
    ctypes.memmove(pointer, ctypes.byref(buffer), size)
    kernel32.GlobalUnlock(handle)

    if not _open_clipboard():
        return False
    try:
        user32.EmptyClipboard()
        # Ownership of `handle` transfers to the clipboard here; freeing it
        # afterwards would be a double free.
        return bool(user32.SetClipboardData(CF_UNICODETEXT, handle))
    finally:
        user32.CloseClipboard()


# --------------------------------------------------------------------------
# Insertion
# --------------------------------------------------------------------------

def paste_text(text: str, restore_clipboard: bool = True) -> None:
    """Put `text` on the clipboard, send Ctrl+V, then put the clipboard back."""
    previous = _clipboard_get() if restore_clipboard else None

    if not _clipboard_set(text):
        raise RuntimeError("could not write to the clipboard")

    _press(VK_CONTROL, VK_V)
    time.sleep(_PASTE_SETTLE)

    if restore_clipboard:
        if previous is not None:
            _clipboard_set(previous)
        else:
            # Nothing recoverable was there -- either it was empty or it held a
            # format this does not carry, an image most likely. Say so rather
            # than leave the transcript sitting on the clipboard silently.
            log.info("previous clipboard was not text; leaving the transcript on it")

    log.info("pasted %d characters", len(text))


def type_text(text: str) -> None:
    """Type `text` as synthetic keystrokes. Fallback only -- see the module docstring.

    Kept for a target that will not accept a paste. It is measurably lossy on
    long strings, so it chunks and paces, and callers should prefer paste_text.
    """
    if not text:
        return

    chunk, pause = 20, 0.01
    units = [ord(ch) for ch in text]
    for start in range(0, len(units), chunk):
        events: list[INPUT] = []
        for unit in units[start : start + chunk]:
            events.append(_key(scan=unit, flags=KEYEVENTF_UNICODE))
            events.append(_key(scan=unit, flags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
        _send(events)
        time.sleep(pause)

    log.warning("typed %d characters (lossy path; DESKTOP_INSERT=paste is safer)", len(text))


def insert(text: str, method: str = "paste") -> None:
    if method == "type":
        type_text(text)
    else:
        paste_text(text)
