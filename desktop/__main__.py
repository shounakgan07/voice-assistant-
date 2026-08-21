"""Entry point: `python -m desktop` from the repo root.

Run it with `pythonw.exe` and there is no console window at all, which is what
a tray app should be. That costs the obvious place to put output: under
pythonw, `sys.stdout` and `sys.stderr` are None, `print` raises, and a logging
handler pointed at a closed stderr fails on the first record. So when there is
nowhere to write, this logs to a file instead -- a background tool that cannot
say why it stopped working is a tool nobody can fix.

Windows only. The hotkey, the tray icon and the insertion are all Win32; there
is no cross-platform path here and pretending otherwise would just move the
failure later.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

# The Microsoft Store build of Python runs inside an MSIX package, and Windows
# redirects everything it writes under %LOCALAPPDATA% into that package's own
# LocalCache -- silently, at the filesystem layer, where Python cannot see it.
# The app then writes a path it can name and the file appears somewhere else,
# so the README's advice ("read %LOCALAPPDATA%\VGVox\desktop.log when the
# hotkey does nothing") points at a path that does not exist, and a tool that
# started and logged looks exactly like one that never started at all.
#
# So the redirect is done here instead of by Windows: same file, same place,
# and now a path the app can print and a person can open.
def _package_family() -> str | None:
    """This process's MSIX package family name, or None if it is not packaged.

    Asked of Windows rather than parsed out of sys.base_prefix. The directory
    under WindowsApps carries the *full* name --
    ...Python.3.12_3.12.2800.0_x64__qbz5n2kfra8p0 -- and the redirect target is
    keyed on the *family* name, ...Python.3.12_qbz5n2kfra8p0. Reconstructing
    one from the other means splitting on underscores and hoping, and the
    version in the middle changes with every Python update.
    """
    import ctypes
    from ctypes import wintypes

    APPMODEL_ERROR_NO_PACKAGE = 15700
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        length = wintypes.UINT(0)
        rc = kernel32.GetCurrentPackageFamilyName(ctypes.byref(length), None)
        if rc == APPMODEL_ERROR_NO_PACKAGE or length.value == 0:
            return None
        buffer = ctypes.create_unicode_buffer(length.value)
        if kernel32.GetCurrentPackageFamilyName(ctypes.byref(length), buffer) != 0:
            return None
        return buffer.value or None
    except (AttributeError, OSError):
        # Pre-Windows-8 has no such export. Nothing there is packaged either.
        return None


def _log_dir() -> Path:
    base = Path(os.getenv("LOCALAPPDATA", Path.home()))
    family = _package_family()
    if not family:
        return base / "VGVox"

    redirected = base / "Packages" / family / "LocalCache" / "Local"
    # Only if it is really there. Being wrong about the log's location is the
    # exact failure this is meant to remove, so an unrecognised layout falls
    # back to the plain path rather than inventing a new one.
    return (redirected / "VGVox") if redirected.is_dir() else (base / "VGVox")


LOG_DIR = _log_dir()


def _say(message: str) -> None:
    """print, or log it where there is no console to print to.

    A windowed build -- pythonw, or the packaged .exe -- has no stdout at all,
    which would make `--check` produce nothing whatsoever: it would look like a
    crash rather than a report. The log is the same place everything else goes
    when there is no console.
    """
    if sys.stdout is not None:
        print(message)
    else:
        logging.getLogger("desktop").info(message)


def _claim_single_instance():
    """Return the mutex handle, or None if this app is already running.

    Two copies means two keyboard hooks, and the hotkey would then start a
    recording and immediately stop it -- with two tray icons to explain why.
    Easy to do once the Start Menu entry and the autostart shortcut both exist,
    so it is refused rather than left to be discovered.

    The handle is returned so the caller can hold it: letting it fall out of
    scope closes the mutex and gives up the claim.
    """
    import ctypes

    ERROR_ALREADY_EXISTS = 183
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.CreateMutexW(None, False, "Local\\VGVox.desktop")
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        return None
    return handle


def _configure_logging(verbose: bool) -> Path | None:
    level = logging.DEBUG if verbose else logging.INFO
    fmt = "%(asctime)s %(levelname)-8s %(name)s: %(message)s"

    if sys.stderr is not None:
        logging.basicConfig(level=level, format=fmt)
        return None

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    path = LOG_DIR / "desktop.log"
    logging.basicConfig(level=level, format=fmt, filename=str(path), filemode="a")
    return path


def main() -> int:
    parser = argparse.ArgumentParser(prog="desktop", description="VG Vox - system-wide clinical dictation.")
    parser.add_argument("--verbose", action="store_true", help="log every step")
    parser.add_argument(
        "--check",
        action="store_true",
        help="report configuration, microphone and model, then exit without installing the hotkey",
    )
    args = parser.parse_args()

    log_path = _configure_logging(args.verbose)

    if sys.platform != "win32":
        _say("desktop/ is Windows-only: the hotkey, tray icon and insertion are all Win32.")
        return 2

    try:
        from .app import DictationApp

        app = DictationApp()

        if args.check:
            import sounddevice as sd

            from . import pipeline

            _say(f"log          : {LOG_DIR / 'desktop.log'}")
            _say(f"hotkey       : {app.hotkey.label()}")
            _say(f"mode         : {app.mode}{' (report mode active)' if app._radiology_wanted() else ''}")
            _say(f"review       : {app.review_mode}")
            _say(f"language     : {app.language or 'auto'}")
            _say(f"insert       : {app.insert_method}")
            _say(f"microphone   : {sd.query_devices(kind='input')['name']}")
            pipeline.warm()
            _say(f"pipeline     : {pipeline.describe()}")

            # Reported only when it is switched on, so an ordinary dictation
            # setup is not made to look like it is missing something.
            if app.mode != "dictation":
                from radiology import engine as radiology_engine

                health = radiology_engine.health()
                _say(f"radiology    : {health.get('templates')} templates, "
                     f"{health.get('exemplars')} exemplars, "
                     f"context={health.get('context_provider')}, "
                     f"llm={'ok' if health.get('ok') else health.get('reason')}")
            return 0

        # Claimed after --check, which is read-only and safe to run alongside a
        # live instance.
        instance = _claim_single_instance()
        if instance is None:
            logging.getLogger("desktop").info("already running; exiting")
            _say("VG Vox is already running - look for the tray icon.")
            return 0

        _say(f"VG Vox running. Press {app.hotkey.label()} to dictate; "
             "right-click the tray icon to quit.")
        _say(f"Log: {LOG_DIR / 'desktop.log'}")
        if log_path:
            logging.getLogger("desktop").info("started; logging to %s", log_path)
        app.run()
        return 0
    except Exception:
        # Under pythonw there is no console for a traceback to land in, and an
        # unhandled one would take the tray icon with it silently.
        logging.getLogger("desktop").exception("failed to start")
        if log_path:
            _message_box(f"VG Vox could not start.\n\nSee {log_path}")
        return 1


def _message_box(text: str) -> None:
    import ctypes

    ctypes.WinDLL("user32").MessageBoxW(None, text, "VG Vox", 0x10)


if __name__ == "__main__":
    raise SystemExit(main())
