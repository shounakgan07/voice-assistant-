"""VG Vox in a window of its own, instead of a tray icon and a browser tab.

The dashboard was already a page, and a page needed a browser: a tab among
twenty other tabs, an address bar reading 127.0.0.1:8756, and the thing that
actually starts a recording sitting in the notification area somewhere else
entirely. Three places to look for one tool.

This puts the same page in a window with the app's own name, its own icon and
its own taskbar button, drawn by the WebView2 runtime that ships with Windows
rather than by a browser. Nothing about the dashboard moves: it is the same
HTML served by the same `webui.serve`, so every endpoint, every guard and the
tkinter fallback are all still there and still work.

**The window is not the app.** Closing it hides it and leaves the tray icon,
the keyboard hook and the loaded models exactly where they were -- the entire
point of a dictation tool is a hotkey that works while you are looking at
something else, and a doctor who closes the report window has not asked to
stop dictating. Quit is still the tray's Quit.

**Why this takes the main thread.** WebView2 runs a WinForms message loop and
WinForms wants the thread it started on. The tray pumps messages too, so one
of the two has to move; the tray is the one that can, because `Tray.run`
creates its window and pumps it inside the same call, which is all a message
loop needs to live on a thread of its own.

**Degrading.** If pywebview or the WebView2 runtime is missing, `available()`
says so and the caller opens the page in the browser as before. A missing
window is a worse-looking dashboard, not a broken one.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

log = logging.getLogger("desktop.appwindow")

TITLE = "VG Vox - Radiology Reporting"

# What the window would like to be: wide enough for the sidebar, the context
# bar and a full report without scrolling. It is only a wish -- `_geometry`
# shrinks it to whatever the screen actually has.
WANTED = (1440, 920)
MIN_SIZE = (1024, 640)

# The identity Windows files the taskbar button under. Without one, a window
# hosted by python.exe is grouped and iconned as Python -- the app's own icon
# is set on the window and simply not the one shown.
APP_ID = "VGVox.RadiologyReporting"

_window = None          # the pywebview Window, once created
_warned_on_hide = False


def available() -> bool:
    """Whether a native window can actually be drawn on this machine.

    Both halves are checked. pywebview imports happily with no backend at all
    and only discovers there is nothing to draw with inside `start()`, which
    is far too late to fall back to the browser gracefully.
    """
    try:
        import importlib

        importlib.import_module("webview")
        guilib = importlib.import_module("webview.guilib")
        return guilib.initialize() is not None
    except Exception:
        log.info("no native window backend; the dashboard will open in a browser",
                 exc_info=True)
        return False


# Breathing room around the window, so it reads as a window rather than as
# the screen. Halved on a display too small to spare it.
MARGIN = 24


def fit(area: tuple[int, int], origin: tuple[int, int] = (0, 0)) -> tuple[int, int, int, int]:
    """Width, height and top-left for a window inside a work area.

    Separate from the Win32 call that supplies the work area because this is
    the part that can be wrong, and the part worth testing: it is what stops
    the footer -- Save draft, Finalise report -- disappearing behind the
    taskbar on a laptop screen.

    The minimum wins over the margin, and over the work area itself. A window
    narrower than MIN_SIZE cannot lay out its three columns, and one that
    overhangs a small screen is still more usable than one whose sidebar and
    report are stacked on top of each other.
    """
    width = max(MIN_SIZE[0], min(WANTED[0], area[0] - 2 * MARGIN))
    height = max(MIN_SIZE[1], min(WANTED[1], area[1] - 2 * MARGIN))
    x = origin[0] + max(0, (area[0] - width) // 2)
    y = origin[1] + max(0, (area[1] - height) // 2)
    return width, height, x, y


def _geometry() -> tuple[int, int, int, int]:
    """Width, height and top-left, fitted to the desktop's work area.

    A fixed 1440x920 is a fine size for a desktop monitor and 100 pixels
    taller than a 1536x864 laptop screen, where it opened with its title bar
    off the left edge and its footer -- Save draft, Finalise report -- hidden
    behind the taskbar. Asking the system how much room there actually is
    costs one call and removes the whole class of problem.

    SPI_GETWORKAREA rather than the screen size: the work area excludes the
    taskbar, which is exactly the strip the buttons were lost behind.

    It answers for the primary monitor only, so on a two-screen desk the
    window opens sized for the primary and can be dragged to the other. That
    is what it should do -- a window that appears on whichever screen the
    doctor is not looking at is a worse failure than a slightly small one.
    """
    import ctypes
    from ctypes import wintypes

    rect = wintypes.RECT()
    try:
        ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0)
        area = (rect.right - rect.left, rect.bottom - rect.top)
        origin = (rect.left, rect.top)
    except Exception:
        log.exception("could not read the work area; using the wanted size")
        return WANTED[0], WANTED[1], 40, 40

    if area[0] <= 0 or area[1] <= 0:
        return WANTED[0], WANTED[1], 40, 40

    return fit(area, origin)


def _claim_taskbar_identity() -> None:
    """Ask for our own taskbar button, before any window exists.

    Windows derives the button -- its icon, its grouping, whether it can be
    pinned -- from the process's Application User Model ID, and a Python
    process has Python's. Setting it here is the difference between a taskbar
    entry that says VG Vox and one that says python.
    """
    import ctypes

    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except Exception:
        # Cosmetic. Not worth failing to open the window over.
        log.debug("could not set the application id", exc_info=True)


def _icon() -> str | None:
    """The .ico beside the packaging spec, if this is running from a checkout.

    A frozen build has it embedded in the exe already, and the window inherits
    it from the process, so returning None there is correct rather than a
    fallback.
    """
    here = Path(__file__).resolve().parent.parent / "packaging" / "vgvox.ico"
    return str(here) if here.exists() else None


# Written while the window is open and removed when it closes. Its presence
# at startup means the last run did not get to close it.
_MARKER = "running.lock"

# The parts of the profile that are only a copy of something else. Local
# Storage is deliberately not among them: it is where the doctor's choice of
# light or dark lives, and throwing that away on every crash would be its own
# small annoyance.
_DISPOSABLE = ("EBWebView/Default/Cache", "EBWebView/Default/Code Cache",
               "EBWebView/Default/GPUCache", "EBWebView/GrShaderCache",
               "EBWebView/ShaderCache")


def _profile() -> str:
    """Where WebView2 keeps its profile, repaired if the last run was killed.

    Given a path at all, because the default is a private session thrown away
    on every exit: the page remembers which theme the doctor chose, and losing
    that on each launch is the kind of small rudeness that makes software feel
    temporary.

    The repair is not hypothetical. Killing this app while WebView2 is writing
    leaves its cache inconsistent, and the next launch opens a window that is
    blank -- not an error, not a stack trace, just an empty page where the
    dashboard should be, with the server behind it answering normally. It took
    a fresh profile to prove that the page itself was fine.

    So an unclean exit throws away the caches, which are only copies of what
    the server will send again anyway, and keeps everything that is not.
    """
    import shutil

    path = Path(os.getenv("LOCALAPPDATA", Path.home())) / "VGVox" / "webview"
    path.mkdir(parents=True, exist_ok=True)

    marker = path / _MARKER
    if marker.exists():
        log.warning("the last run did not close cleanly; clearing the cached "
                    "page so the window is not left blank")
        for name in _DISPOSABLE:
            shutil.rmtree(path / name, ignore_errors=True)
    try:
        marker.write_text("open", encoding="utf-8")
    except OSError:
        log.debug("could not mark the profile as open", exc_info=True)
    return str(path)


def _profile_closed(folder: str) -> None:
    try:
        (Path(folder) / _MARKER).unlink(missing_ok=True)
    except OSError:
        log.debug("could not clear the profile marker", exc_info=True)


def start(url: str, on_hidden=None) -> None:
    """Open the window and pump it. Blocks until the window is destroyed.

    `on_hidden` is called the first time the doctor closes the window, so the
    tray can say that the hotkey is still armed. Once, not every time: a
    notification that appears every single close is a notification that gets
    turned off.
    """
    global _window, _warned_on_hide

    import webview

    _claim_taskbar_identity()
    width, height, x, y = _geometry()

    _window = webview.create_window(
        TITLE,
        url,
        width=width, height=height, x=x, y=y,
        min_size=MIN_SIZE,
        background_color="#F4F6F8",   # the page's own paper colour, so no white flash
        text_select=True,             # it is a clinical report; it has to be copyable
        confirm_close=False,          # closing does not lose anything -- it hides
    )

    def _hide_instead_of_closing():
        global _warned_on_hide
        _window.hide()
        # "It vanished" is a support call, and a log that says nothing about it
        # turns that call into a guess.
        log.info("app window hidden; the hotkey is still armed")
        if not _warned_on_hide:
            _warned_on_hide = True
            if on_hidden is not None:
                try:
                    on_hidden()
                except Exception:
                    log.exception("could not announce that the app is still running")
        return False   # cancels the close; the window is hidden, not destroyed

    _window.events.closing += _hide_instead_of_closing

    profile = _profile()
    log.info("app window on %s (%dx%d at %d,%d)", url, width, height, x, y)
    try:
        webview.start(
            icon=_icon(),
            private_mode=False,
            storage_path=profile,
            http_server=False,   # the dashboard is already served by webui.serve
        )
    finally:
        # Only a clean return clears it. A kill never reaches here, which is
        # exactly the case the marker exists to notice.
        _profile_closed(profile)
    log.info("app window closed")
    _window = None


def show() -> None:
    """Bring the window back. Safe to call from any thread.

    Two steps, because the first is not enough. `Window.show` un-hides and
    calls `Activate`, and Windows refuses to hand the foreground to a process
    the user is not currently interacting with -- the taskbar button flashes
    instead. That refusal is right for software that wants attention and wrong
    here: the doctor pressed our hotkey, spoke, and pressed it again, and the
    report they asked for should be in front of them rather than blinking
    amber at the bottom of the screen.

    So the second step is the documented way round it: attach our input queue
    to the foreground window's thread for the length of one
    `SetForegroundWindow`, which makes the two threads share a notion of who
    is active, and detach immediately. If any of it fails the window is still
    shown -- just possibly behind something.
    """
    if _window is None:
        return
    _window.show()
    _force_foreground()


def _force_foreground() -> None:
    import ctypes
    from ctypes import wintypes

    SW_RESTORE = 9

    try:
        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, TITLE)
        if not hwnd:
            return
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)

        ours = user32.GetWindowThreadProcessId(hwnd, None)
        theirs = user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), None)
        if theirs and ours and theirs != ours:
            user32.AttachThreadInput(wintypes.DWORD(theirs), wintypes.DWORD(ours), True)
            try:
                user32.SetForegroundWindow(hwnd)
                user32.BringWindowToTop(hwnd)
            finally:
                user32.AttachThreadInput(wintypes.DWORD(theirs), wintypes.DWORD(ours), False)
        else:
            user32.SetForegroundWindow(hwnd)
    except Exception:
        # Cosmetic in the worst case: the window is shown either way.
        log.debug("could not bring the window to the front", exc_info=True)


def close() -> None:
    """Destroy the window so `start()` returns and the process can exit."""
    if _window is not None:
        try:
            _window.destroy()
        except Exception:
            log.exception("could not close the app window")


def is_open() -> bool:
    return _window is not None
