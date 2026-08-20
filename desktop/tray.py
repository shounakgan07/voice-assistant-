"""Tray icon, context menu, and the message loop everything else runs on.

A background tool with no window needs somewhere to say what it is doing. The
icon carries the state -- grey idle, red recording, amber working -- because
during a dictation the doctor is looking at their EMR, not at this. A tool that
is silently not recording is worse than one that is visibly broken.

The message loop lives here because Windows requires one on the thread that
owns the keyboard hook, and the tray icon needs a window to deliver its
callbacks to. One loop serves both.
"""

from __future__ import annotations

import ctypes
import logging
import queue
from ctypes import wintypes

from ._icon_data import LOGO_BGRA, SIZE
from .win32 import (
    ICONINFO,
    NOTIFYICONDATAW,
    WM_APP,
    WM_COMMAND,
    WM_DESTROY,
    WM_LBUTTONUP,
    WM_RBUTTONUP,
    WNDCLASSW,
    WNDPROC,
    gdi32,
    kernel32,
    shell32,
    user32,
)

log = logging.getLogger("desktop.tray")

NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 0x01, 0x02, 0x04, 0x10

WM_TRAY = WM_APP + 1
WM_DRAIN = WM_APP + 2

ID_TOGGLE, ID_QUIT, ID_DASHBOARD = 1, 2, 3

MF_STRING = 0x0000
TPM_RIGHTBUTTON = 0x0002

# Alpha-blended BGRA, so the dot reads on a light or dark taskbar.
STATE_COLOURS = {
    "idle": (0x9A, 0x9A, 0x9A),
    "recording": (0x40, 0x40, 0xE0),
    "busy": (0x30, 0xB0, 0xF0),
    "error": (0x40, 0x40, 0xE0),
}


def _make_icon(bgr: tuple[int, int, int]):
    """The VG Vox monogram at 16x16 with a state dot in the corner, as an HICON.

    Both jobs, deliberately. The logo alone would be branding bought at the cost
    of the one thing this icon exists for -- the note at the top of this module
    is not decoration, a dictation that is silently not recording is the failure
    that matters. So the mark says which app this is and a small dot in the
    bottom-right corner says what it is doing, and neither displaces the other.

    The base is generated from logo.png by packaging/make_icon.py and embedded
    as premultiplied BGRA, so this still needs no image library at runtime.
    """
    size = SIZE
    pixels = bytearray(LOGO_BGRA)
    b, g, r = bgr

    # Bottom-right, roughly 6px across. Small enough to leave the mark readable,
    # big enough to tell red from grey at a glance on a taskbar.
    cx = cy = size - 4.0
    radius = 3.1

    for y in range(size):
        for x in range(size):
            dist = ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5
            # A one-pixel soft edge; a hard cutoff looks visibly jagged at 16px.
            alpha = max(0.0, min(1.0, radius - dist))
            if alpha <= 0.0:
                continue
            i = (y * size + x) * 4
            keep = 1.0 - alpha
            # Source-over onto a premultiplied base.
            pixels[i + 0] = min(255, int(b * alpha + pixels[i + 0] * keep))
            pixels[i + 1] = min(255, int(g * alpha + pixels[i + 1] * keep))
            pixels[i + 2] = min(255, int(r * alpha + pixels[i + 2] * keep))
            pixels[i + 3] = min(255, int(255 * alpha + pixels[i + 3] * keep))

    colour = gdi32.CreateBitmap(size, size, 1, 32, bytes(pixels))
    mask = gdi32.CreateBitmap(size, size, 1, 1, bytes(size * 2))

    info = ICONINFO()
    info.fIcon = True
    info.hbmMask = mask
    info.hbmColor = colour
    icon = user32.CreateIconIndirect(ctypes.byref(info))

    gdi32.DeleteObject(colour)
    gdi32.DeleteObject(mask)
    return icon


class Tray:
    def __init__(self, title: str, on_toggle, on_quit, overlay=None, on_dashboard=None):
        self.title = title
        self.on_toggle = on_toggle
        self.on_quit = on_quit
        # Optional, so a build without the dashboard shows a menu without it
        # rather than an entry that does nothing.
        self.on_dashboard = on_dashboard
        # Owned here only because a Win32 window belongs to the thread that
        # created it, and this class owns the message-loop thread. The overlay
        # is otherwise independent of the tray.
        self.overlay = overlay
        self._tip = title
        self._state = "idle"
        # Icon updates arrive from the worker thread. Shell_NotifyIconW is
        # marshalled back to the UI thread through this rather than called
        # across threads.
        self._pending: queue.Queue = queue.Queue()
        self._icons: dict[str, int] = {}
        self._hwnd = None
        self._proc = WNDPROC(self._wndproc)
        self._data = None

    # -- setup -------------------------------------------------------------

    def _create_window(self) -> None:
        hinst = kernel32.GetModuleHandleW(None)
        cls = WNDCLASSW()
        cls.lpfnWndProc = self._proc
        cls.hInstance = hinst
        cls.lpszClassName = "VGVoxTray"
        if not user32.RegisterClassW(ctypes.byref(cls)):
            raise ctypes.WinError(ctypes.get_last_error())
        self._cls = cls  # keep alive; it holds the WNDPROC reference

        self._hwnd = user32.CreateWindowExW(
            0, "VGVoxTray", "VG Vox", 0,
            0, 0, 0, 0, None, None, hinst, None,
        )
        if not self._hwnd:
            raise ctypes.WinError(ctypes.get_last_error())

    def _add_icon(self) -> None:
        for name, colour in STATE_COLOURS.items():
            self._icons[name] = _make_icon(colour)

        data = NOTIFYICONDATAW()
        data.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        data.hWnd = self._hwnd
        data.uID = 1
        data.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        data.uCallbackMessage = WM_TRAY
        data.hIcon = self._icons["idle"]
        data.szTip = self._tip[:127]
        if not shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(data)):
            raise ctypes.WinError(ctypes.get_last_error())
        self._data = data

    # -- public, callable from any thread ----------------------------------

    def set_state(self, state: str, tip: str | None = None) -> None:
        self._pending.put(("state", state, tip))
        if self._hwnd:
            user32.PostMessageW(self._hwnd, WM_DRAIN, 0, 0)

    def notify(self, title: str, message: str) -> None:
        """A balloon, for the things the icon cannot say -- errors, mostly."""
        self._pending.put(("balloon", title, message))
        if self._hwnd:
            user32.PostMessageW(self._hwnd, WM_DRAIN, 0, 0)

    def quit(self) -> None:
        if self._hwnd:
            user32.PostMessageW(self._hwnd, WM_DESTROY, 0, 0)

    # -- UI thread ---------------------------------------------------------

    def _drain(self) -> None:
        while True:
            try:
                item = self._pending.get_nowait()
            except queue.Empty:
                return
            if item[0] == "state":
                _, state, tip = item
                self._state = state
                if self._data is not None:
                    self._data.uFlags = NIF_ICON | NIF_TIP
                    self._data.hIcon = self._icons.get(state, self._icons["idle"])
                    self._data.szTip = (tip or self._tip)[:127]
                    shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(self._data))
            elif item[0] == "balloon":
                _, title, message = item
                if self._data is not None:
                    self._data.uFlags = NIF_INFO
                    self._data.szInfoTitle = title[:63]
                    self._data.szInfo = message[:255]
                    shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(self._data))

    def _show_menu(self) -> None:
        menu = user32.CreatePopupMenu()
        label = "Stop dictation" if self._state == "recording" else "Start dictation"
        user32.AppendMenuW(menu, MF_STRING, ID_TOGGLE, label)
        if self.on_dashboard:
            user32.AppendMenuW(menu, MF_STRING, ID_DASHBOARD, "Reporting dashboard")
        user32.AppendMenuW(menu, MF_STRING, ID_QUIT, "Quit")

        point = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(point))
        # Required by TrackPopupMenu: without the foreground call the menu will
        # not dismiss when the user clicks away from it.
        user32.SetForegroundWindow(self._hwnd)
        user32.TrackPopupMenu(menu, TPM_RIGHTBUTTON, point.x, point.y, 0, self._hwnd, None)
        user32.PostMessageW(self._hwnd, 0, 0, 0)
        user32.DestroyMenu(menu)

    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == WM_DRAIN:
            self._drain()
            return 0
        if msg == WM_TRAY:
            if lparam == WM_LBUTTONUP:
                self.on_toggle()
            elif lparam == WM_RBUTTONUP:
                self._show_menu()
            return 0
        if msg == WM_COMMAND:
            command = wparam & 0xFFFF
            if command == ID_TOGGLE:
                self.on_toggle()
            elif command == ID_DASHBOARD and self.on_dashboard:
                self.on_dashboard()
            elif command == ID_QUIT:
                user32.PostMessageW(hwnd, WM_DESTROY, 0, 0)
            return 0
        if msg == WM_DESTROY:
            self._remove_icon()
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _remove_icon(self) -> None:
        if self.overlay is not None:
            self.overlay.destroy()
        if self._data is not None:
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._data))
            self._data = None
        for icon in self._icons.values():
            user32.DestroyIcon(icon)
        self._icons = {}

    # -- loop --------------------------------------------------------------

    def run(self) -> None:
        """Pump messages until the icon is quit. Blocks the calling thread."""
        self._create_window()
        self._add_icon()
        if self.overlay is not None:
            try:
                self.overlay.create()
            except Exception:
                # A missing progress pill is a cosmetic loss; refusing to start
                # the tray over it would cost the doctor the whole tool.
                log.exception("overlay unavailable; continuing without it")
                self.overlay = None
        self.set_state("idle")

        msg = wintypes.MSG()
        while True:
            result = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if result == 0 or result == -1:
                break
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        self.on_quit()
        log.info("tray closed")
