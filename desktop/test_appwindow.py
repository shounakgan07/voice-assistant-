r"""Tests for fitting the app window to the screen it opens on.

One bug, twice. Both times the window opened larger than the display and the
footer -- Insert into application, Save draft, Finalise report -- sat under
the taskbar, where a radiologist could see a finished report and had no way to
sign it. A dashboard whose last row is unreachable is worse than no dashboard,
because it looks like it works.

So the properties are blunt: never taller than the space available, never
wider, never off the left or top edge, and never smaller than the width the
three-column layout needs -- in that order of precedence, because a window
that overhangs a tiny screen can still be dragged, and one whose columns have
collapsed cannot be fixed at all.

Run: venv\Scripts\python.exe -m desktop.test_appwindow
"""

import sys

from .appwindow import MARGIN, MIN_SIZE, WANTED, fit

_results: list[tuple[bool, str, str]] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    _results.append((bool(condition), name, detail))


# (label, work area) -- the work area, not the screen: it is the taskbar the
# footer was hiding behind.
SCREENS = [
    ("this laptop, 125% scaling", (1536, 816)),
    ("the same laptop at 100%", (1920, 1032)),
    ("an old 1366x768 panel", (1366, 728)),
    ("a 1080p desktop monitor", (1920, 1040)),
    ("a 4K monitor", (3840, 2120)),
    ("a tall pivoted display", (1080, 1880)),
]

for label, area in SCREENS:
    w, h, x, y = fit(area)
    check(f"{label}: fits across", w <= max(area[0], MIN_SIZE[0]), f"{w} in {area[0]}")
    check(f"{label}: fits down", h <= max(area[1], MIN_SIZE[1]), f"{h} in {area[1]}")
    check(f"{label}: on screen", x >= 0 and y >= 0, f"at {x},{y}")
    check(f"{label}: wide enough to lay out", w >= MIN_SIZE[0], str(w))
    check(f"{label}: tall enough to lay out", h >= MIN_SIZE[1], str(h))
    check(f"{label}: never larger than wanted", w <= WANTED[0] and h <= WANTED[1],
          f"{w}x{h} vs {WANTED}")

# The screen that started this. 920 was the height asked for and 816 was the
# room there was, and the difference went under the taskbar.
w, h, x, y = fit((1536, 816))
check("the laptop that hid the footer keeps it", h <= 816, str(h))
check("and the window is centred there", y == (816 - h) // 2, f"y={y}, h={h}")

# A work area with a taskbar down the left-hand side does not start at zero.
w, h, x, y = fit((1456, 1040), origin=(80, 0))
check("a side taskbar shifts the window right", x >= 80, f"x={x}")

# Smaller than anything the layout supports. Overhanging is the lesser evil:
# the window can be dragged, a collapsed layout cannot be uncollapsed.
w, h, _, _ = fit((800, 600))
check("a tiny display still gets a usable window", (w, h) == MIN_SIZE, f"{w}x{h}")

# Room for exactly the wanted size plus its margins, and no more.
exact = (WANTED[0] + 2 * MARGIN, WANTED[1] + 2 * MARGIN)
w, h, x, y = fit(exact)
check("an exactly-sized display gets the wanted size", (w, h) == WANTED, f"{w}x{h}")
check("and the margin it was promised", x == MARGIN and y == MARGIN, f"{x},{y}")

# Every dimension is a whole number of pixels; a float here reaches Win32 and
# is rejected rather than rounded.
for label, area in SCREENS:
    check(f"{label}: whole pixels",
          all(isinstance(v, int) for v in fit(area)), str(fit(area)))


if __name__ == "__main__":
    failures = [r for r in _results if not r[0]]
    for ok, name, detail in _results:
        if not ok:
            print(f"  FAIL  {name}\n        {detail}")
    print(f"\n{len(_results) - len(failures)}/{len(_results)} passed")
    sys.exit(1 if failures else 0)
