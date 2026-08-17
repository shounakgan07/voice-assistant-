"""The floating pill that shows a dictation is live.

A global hotkey has no window, which is the point of it and also its worst
property: the only feedback that the microphone is open is a 16px tray icon the
doctor is not looking at. They are looking at the EMR. This puts a small frosted
pill at the bottom of the screen with the mark and a meter that moves with the
voice, so "am I recording?" and "is it hearing me?" are answered without looking
away from the field being dictated into.

Four constraints shape the implementation, and the first two are the ones that
would break the tool rather than merely look wrong:

**It must never take focus.** inject.py captures the target window when
recording *starts* and restores it before pasting. A banner that activated
itself would become the foreground window and break insertion on every single
dictation. Hence WS_EX_NOACTIVATE and ShowWindow(SW_SHOWNOACTIVATE).

**It must not eat clicks.** WS_EX_TRANSPARENT passes every click through, so the
pill cannot come between the doctor and a button it happens to sit on.

**The glass has to be real.** A layered window composites a bitmap and cannot
see what is behind it, so no amount of alpha makes it frosted -- it just makes
it a dimmer slab. The blur comes from SetWindowCompositionAttribute, with the
window region clipped to the pill so the frost follows the rounded shape rather
than a rectangle around it. Where that API is missing the fill alpha is raised
and the pill degrades to plain translucency.

**It has to be sharp.** The message-loop thread opts into per-monitor DPI, and
every dimension below is authored at 100% and scaled. Without that, a 232px pill
is drawn into a 1280-wide virtual desktop and stretched onto a 1920 panel.

The window belongs to the thread that creates it, which must be the message-loop
thread, because Windows delivers WM_TIMER there. Recording is driven from the
worker, so show/hide are marshalled across with PostMessage.
"""

from __future__ import annotations

import ctypes
import logging
from ctypes import wintypes

import numpy as np

from ._icon_data import OVERLAY_MARKS
from .win32 import (
    AC_SRC_ALPHA,
    AC_SRC_OVER,
    BI_RGB,
    BITMAPINFO,
    BLENDFUNCTION,
    DIB_RGB_COLORS,
    SIZE,
    SW_HIDE,
    SW_SHOWNOACTIVATE,
    ULW_ALPHA,
    WM_APP,
    WM_DESTROY,
    WM_TIMER,
    WNDCLASSW,
    WNDPROC,
    WS_EX_LAYERED,
    WS_EX_NOACTIVATE,
    WS_EX_TOOLWINDOW,
    WS_EX_TOPMOST,
    WS_EX_TRANSPARENT,
    WS_POPUP,
    dpi_for_window,
    enable_acrylic,
    gdi32,
    kernel32,
    round_window_corners,
    set_thread_dpi_aware,
    user32,
    work_area,
)

log = logging.getLogger("desktop.overlay")

WM_OVERLAY = WM_APP + 10
TIMER_ID = 1
FRAME_MS = 33            # ~30 fps; the meter should look continuous, not stepped

# Authored at 100% scaling. Everything is multiplied by the display scale.
WIDTH, HEIGHT = 202, 56
MARGIN_BOTTOM = 76
BARS = 13
BAR_W = 4
BAR_GAP = 4
BAR_MIN = 4
BAR_MAX = 28
MARK_BOX = 36
PAD_LEFT = 15
PAD_RIGHT = 17

# The acrylic tint, ARGB. Dark and only two-thirds opaque, so the blurred
# desktop reads through it as frost rather than as paint.
TINT_ARGB = 0xA6121216
# Fallback fill for machines where the composition API is unavailable, applied
# to the layered bitmap itself. Heavier, because there is no blur to help.
FALLBACK_BGR = (18, 16, 14)
FALLBACK_ALPHA = 214

BORDER_RGB = (255, 255, 255)
BORDER_ALPHA = 40

# Monochrome, deliberately. Colour on a surface this small reads as an alert,
# and there is nothing here to be alarmed about -- the tray icon already carries
# state in colour for the case where something is wrong. Recording is white and
# transcribing is grey, which the travelling-wave motion distinguishes anyway.
BAR_BGR = {
    "recording": (255, 255, 255),
    "busy": (170, 170, 170),
}


def _rounded_mask(w: int, h: int, radius: float) -> np.ndarray:
    """Float 0..1 coverage for a rounded rectangle, with a one-pixel soft edge."""
    ys, xs = np.mgrid[0:h, 0:w].astype("float32")
    dx = np.maximum(np.maximum((radius - 0.5) - xs, xs - (w - radius - 0.5)), 0.0)
    dy = np.maximum(np.maximum((radius - 0.5) - ys, ys - (h - radius - 0.5)), 0.0)
    return np.clip(radius - np.sqrt(dx * dx + dy * dy), 0.0, 1.0)


class Overlay:
    """A frosted always-on-top pill. Created and driven on the UI thread."""

    def __init__(self):
        self._hwnd = None
        self._dc = None
        self._bitmap = None
        self._old = None
        self._pixels = None
        self._proc = WNDPROC(self._wndproc)
        self._state = None
        self._smoothed = np.zeros(BARS, dtype="float32")
        self._phase = 0
        self._background = None
        self._acrylic = False
        self._rounded = False
        self._bar_masks: dict[int, np.ndarray] = {}
        self.scale = 1.0
        self.level_source = None

    # -- geometry ------------------------------------------------------------

    def _s(self, value: float) -> int:
        return max(1, int(round(value * self.scale)))

    # -- construction, on the UI thread -------------------------------------

    def create(self) -> None:
        aware = set_thread_dpi_aware()

        hinst = kernel32.GetModuleHandleW(None)
        cls = WNDCLASSW()
        cls.lpfnWndProc = self._proc
        cls.hInstance = hinst
        cls.lpszClassName = "VGVoxOverlay"
        user32.RegisterClassW(ctypes.byref(cls))

        self._hwnd = user32.CreateWindowExW(
            WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST
            | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
            "VGVoxOverlay", "VG Vox", WS_POPUP,
            0, 0, 10, 10, None, None, hinst, None,
        )
        if not self._hwnd:
            raise ctypes.WinError(ctypes.get_last_error())

        self.scale = dpi_for_window(self._hwnd) / 96.0 if aware else 1.0
        self.w, self.h = self._s(WIDTH), self._s(HEIGHT)
        self.radius = self.h / 2.0

        self._acrylic = enable_acrylic(self._hwnd, TINT_ARGB)
        self._rounded = round_window_corners(self._hwnd) if self._acrylic else False

        self._make_surface()
        self._background = self._compose_background()
        log.info(
            "overlay ready: %dx%d at %.0f%% scaling, acrylic=%s, dwm_corners=%s",
            self.w, self.h, self.scale * 100, self._acrylic, self._rounded,
        )

    def _make_surface(self) -> None:
        info = BITMAPINFO()
        info.bmiHeader.biSize = ctypes.sizeof(info.bmiHeader)
        info.bmiHeader.biWidth = self.w
        info.bmiHeader.biHeight = -self.h        # negative: top-down rows
        info.bmiHeader.biPlanes = 1
        info.bmiHeader.biBitCount = 32
        info.bmiHeader.biCompression = BI_RGB

        bits = ctypes.c_void_p()
        screen = user32.GetDC(None)
        try:
            self._dc = gdi32.CreateCompatibleDC(screen)
            self._bitmap = gdi32.CreateDIBSection(
                screen, ctypes.byref(info), DIB_RGB_COLORS, ctypes.byref(bits), None, 0
            )
        finally:
            user32.ReleaseDC(None, screen)

        if not self._bitmap:
            raise ctypes.WinError(ctypes.get_last_error())
        self._old = gdi32.SelectObject(self._dc, self._bitmap)

        buf = (ctypes.c_ubyte * (self.w * self.h * 4)).from_address(bits.value)
        self._pixels = np.frombuffer(buf, dtype="uint8").reshape(self.h, self.w, 4)

    def _mark(self) -> np.ndarray:
        """The keyed monogram at the size nearest this display's scaling."""
        want = self._s(MARK_BOX)
        size = min(OVERLAY_MARKS, key=lambda s: abs(s - want))
        art = np.frombuffer(OVERLAY_MARKS[size], dtype="uint8").astype("float32")
        return art.reshape(size, size, 4)

    def _compose_background(self) -> np.ndarray:
        """Pill, border and mark: everything that does not change per frame."""
        frame = np.zeros((self.h, self.w, 4), dtype="float32")

        # Who owns the shape depends on what the compositor gave us.
        #
        # With acrylic, DWM paints the frosted surface across the whole window
        # rectangle -- it ignores SetWindowRgn, which was measured, not assumed
        # -- so drawing a pill into the bitmap would leave frost outside it in
        # the corners. DWM's own corner preference is the only thing that clips
        # it, so where that works the compositor owns the shape entirely and
        # this draws nothing but content.
        #
        # Without acrylic there is no frost to clip, and the fill and rim in the
        # bitmap are the whole widget.
        if not self._acrylic:
            coverage = _rounded_mask(self.w, self.h, self.radius)
            fill = coverage * (FALLBACK_ALPHA / 255.0)
            for i, value in enumerate(FALLBACK_BGR):
                frame[:, :, i] = value * fill
            frame[:, :, 3] = 255.0 * fill

            line = self._s(1)
            inner = _rounded_mask(self.w, self.h, self.radius - line)
            inner = np.clip(inner - (1.0 - coverage), 0.0, 1.0)
            rim = np.clip(coverage - inner, 0.0, 1.0) * (BORDER_ALPHA / 255.0)
            for i, value in enumerate((BORDER_RGB[2], BORDER_RGB[1], BORDER_RGB[0])):
                frame[:, :, i] = value * rim + frame[:, :, i] * (1.0 - rim)
            frame[:, :, 3] = 255.0 * rim + frame[:, :, 3] * (1.0 - rim)

        mark = self._mark()
        size = mark.shape[0]
        y0 = (self.h - size) // 2
        x0 = self._s(PAD_LEFT)
        region = frame[y0:y0 + size, x0:x0 + size]
        alpha = mark[:, :, 3:4] / 255.0
        region[:] = mark + region * (1.0 - alpha)
        return frame

    # -- public, callable from any thread -----------------------------------

    def show(self, state: str) -> None:
        if self._hwnd:
            user32.PostMessageW(self._hwnd, WM_OVERLAY, 1 if state == "recording" else 2, 0)

    def hide(self) -> None:
        if self._hwnd:
            user32.PostMessageW(self._hwnd, WM_OVERLAY, 0, 0)

    def destroy(self) -> None:
        if self._hwnd:
            user32.DestroyWindow(self._hwnd)
            self._hwnd = None

    # -- painting ------------------------------------------------------------

    def _bar_heights(self) -> np.ndarray:
        level = 0.0
        if self._state == "recording" and self.level_source is not None:
            try:
                level = float(self.level_source())
            except Exception:      # a meter must never take the app down
                level = 0.0
            # Speech sits low on a linear scale; the root opens up the quiet end.
            level = min(1.0, max(0.0, level) ** 0.5 * 1.7)
        elif self._state == "busy":
            # Nothing is being heard while transcribing, so show motion that is
            # honestly not a level: a travelling wave.
            self._phase += 1
            idx = np.arange(BARS)
            self._smoothed = 0.30 + 0.32 * np.sin((idx - self._phase * 0.3) * 0.7) ** 2
            return (BAR_MIN + self._smoothed * (BAR_MAX - BAR_MIN))

        # Scroll left, newest on the right: a history, so a pause reads as a
        # flat tail rather than as the whole meter dropping at once.
        self._smoothed[:-1] = self._smoothed[1:]
        prev = self._smoothed[-1]
        # Fast attack, slow release -- a peak should register, a drop should not
        # make the meter look broken.
        self._smoothed[-1] = level if level > prev else prev * 0.72 + level * 0.28
        return (BAR_MIN + self._smoothed * (BAR_MAX - BAR_MIN))

    def _bar_mask(self, w: int, h: int) -> np.ndarray:
        key = h
        mask = self._bar_masks.get(key)
        if mask is None:
            mask = _rounded_mask(w, h, w / 2.0)
            self._bar_masks[key] = mask
        return mask

    def _paint(self) -> None:
        frame = self._background.copy()
        colour = BAR_BGR.get(self._state, BAR_BGR["recording"])
        heights = self._bar_heights()

        bw, gap = self._s(BAR_W), self._s(BAR_GAP)
        total = BARS * bw + (BARS - 1) * gap
        x = self.w - self._s(PAD_RIGHT) - total
        centre = self.h // 2

        for i in range(BARS):
            h = self._s(float(heights[i]))
            if h % 2:
                h += 1
            top = centre - h // 2
            mask = self._bar_mask(bw, h)[:, :, None]
            region = frame[top:top + h, x:x + bw]
            if region.shape[:2] == mask.shape[:2]:
                tint = np.empty_like(region)
                for c, value in enumerate(colour):
                    tint[:, :, c] = value
                tint[:, :, 3] = 255.0
                region[:] = tint * mask + region * (1.0 - mask)
            x += bw + gap

        self._pixels[:] = np.clip(frame, 0, 255).astype("uint8")
        self._blit()

    def _blit(self) -> None:
        left, _top, right, bottom = work_area()
        pos = wintypes.POINT(
            (left + right) // 2 - self.w // 2,
            bottom - self._s(MARGIN_BOTTOM) - self.h,
        )
        size = SIZE(self.w, self.h)
        src = wintypes.POINT(0, 0)
        blend = BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)

        screen = user32.GetDC(None)
        try:
            user32.UpdateLayeredWindow(
                self._hwnd, screen, ctypes.byref(pos), ctypes.byref(size),
                self._dc, ctypes.byref(src), 0, ctypes.byref(blend), ULW_ALPHA,
            )
        finally:
            user32.ReleaseDC(None, screen)

    # -- window procedure ----------------------------------------------------

    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == WM_OVERLAY:
            if wparam == 0:
                if self._state is not None:
                    self._state = None
                    user32.KillTimer(hwnd, TIMER_ID)
                    user32.ShowWindow(hwnd, SW_HIDE)
                    log.debug("overlay hidden")
            else:
                first = self._state is None
                self._state = "recording" if wparam == 1 else "busy"
                if first:
                    self._smoothed[:] = 0.0
                    self._paint()
                    user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
                    user32.SetTimer(hwnd, TIMER_ID, FRAME_MS, None)
                    log.debug("overlay shown (%s)", self._state)
            return 0

        if msg == WM_TIMER and self._state is not None:
            self._paint()
            return 0

        if msg == WM_DESTROY:
            user32.KillTimer(hwnd, TIMER_ID)
            if self._dc:
                if self._old:
                    gdi32.SelectObject(self._dc, self._old)
                gdi32.DeleteDC(self._dc)
                self._dc = None
            if self._bitmap:
                gdi32.DeleteObject(self._bitmap)
                self._bitmap = None
            return 0

        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)
