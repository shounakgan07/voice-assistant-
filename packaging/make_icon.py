"""Turns logo.png into the two icons the app actually needs.

    server\\venv\\Scripts\\python.exe packaging\\make_icon.py

One image cannot serve both jobs, so this produces two:

  packaging/vgvox.ico    The executable icon. Multi-resolution: the full lockup
                         at 48px and up, the monogram alone at 32 and 16. The
                         tagline is 14px tall in a 378px image -- at a 16px icon
                         that is a third of a pixel, and a grey smudge reads
                         worse than an honest crop.

  desktop/_icon_data.py  The 16x16 tray base as raw BGRA. Embedded as bytes
                         rather than shipped as a file because tray.py draws its
                         icons with no image library at runtime, and a data file
                         is one more thing that can go missing inside a one-file
                         exe.

Pillow is needed to run this, but only to run this -- it is a build-time
dependency, not a runtime one, and is deliberately absent from
desktop/requirements.txt. Re-run it whenever logo.png changes.
"""

from __future__ import annotations

import base64
import struct
import textwrap
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
LOGO = ROOT / "logo.png"
ICO_OUT = ROOT / "packaging" / "vgvox.ico"
TRAY_OUT = ROOT / "desktop" / "_icon_data.py"

# Sizes taking the full lockup, and sizes taking the monogram only.
#
# The cut is at 128px because that is where the tagline actually becomes
# legible -- not where it theoretically should. Rendered at 64 and 48 the two
# tagline lines are grey noise and the wordmark is cramped, and both read worse
# than the monogram alone. Explorer's large-icon views get the lockup; the
# taskbar, Alt-Tab and the title bar get the mark.
FULL_SIZES = [256, 128]
MARK_SIZES = [64, 48, 32, 16]

# The mark as drawn inside the recording overlay's pill, at 100%, 125%, 150%
# and 200% display scaling. Precomputed rather than resampled at runtime: the
# overlay has no image library, and a nearest-neighbour upscale of a 36px mark
# is precisely the softness the DPI work is meant to remove.
OVERLAY_MARKS = [36, 45, 54, 72]


def content_bands(im: Image.Image, threshold: int = 60) -> list[tuple[int, int]]:
    """Row ranges that contain something brighter than the background."""
    grey = im.convert("L")
    w, h = grey.size
    px = grey.load()

    bands: list[tuple[int, int]] = []
    start = None
    for y in range(h):
        lit = max(px[x, y] for x in range(w)) > threshold
        if lit and start is None:
            start = y
        elif not lit and start is not None:
            bands.append((start, y - 1))
            start = None
    if start is not None:
        bands.append((start, h - 1))
    return bands


def monogram_box(im: Image.Image) -> tuple[int, int, int, int]:
    """A square box around the mark: the tallest content band, not the text.

    Derived rather than hard-coded so a redrawn logo.png does not silently
    produce an icon cropped through the middle of the letters.
    """
    bands = content_bands(im)
    if not bands:
        raise SystemExit("logo.png looks blank -- no content found")

    top, bottom = max(bands, key=lambda b: b[1] - b[0])
    pad = int((bottom - top) * 0.10)
    top, bottom = max(0, top - pad), min(im.height - 1, bottom + pad)

    side = bottom - top + 1
    centre_x = im.width // 2
    left = max(0, centre_x - side // 2)
    right = min(im.width, left + side)
    return (left, top, right, top + side)


def squared(im: Image.Image) -> Image.Image:
    """Pad to a square on the logo's own background colour."""
    side = max(im.size)
    bg = im.getpixel((0, 0))
    out = Image.new("RGBA", (side, side), bg)
    out.paste(im, ((side - im.width) // 2, (side - im.height) // 2), im)
    return out


def rounded(im: Image.Image, radius_ratio: float = 0.18) -> Image.Image:
    """Round the corners so a dark tile does not read as a black box."""
    out = im.copy()
    mask = Image.new("L", im.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, im.width - 1, im.height - 1),
        radius=max(1, int(im.width * radius_ratio)),
        fill=255,
    )
    out.putalpha(mask)
    return out


def write_ico(images: list[Image.Image], path: Path) -> None:
    """Assemble a multi-resolution .ico with PNG payloads.

    Hand-assembled rather than Image.save(format='ICO'), which resizes one
    source for every entry -- the whole point here is that 16px and 256px carry
    *different* artwork.
    """
    payloads = []
    for im in images:
        buf = BytesIO()
        im.save(buf, format="PNG")
        payloads.append(buf.getvalue())

    offset = 6 + 16 * len(payloads)
    header = struct.pack("<HHH", 0, 1, len(payloads))
    entries, blobs = b"", b""

    for im, data in zip(images, payloads):
        side = 0 if im.width >= 256 else im.width
        entries += struct.pack(
            "<BBBBHHII", side, side, 0, 0, 1, 32, len(data), offset
        )
        blobs += data
        offset += len(data)

    path.write_bytes(header + entries + blobs)


def keyed(im: Image.Image) -> Image.Image:
    """Replace the logo's black backdrop with transparency.

    The mark is drawn light-on-black. Composited onto a frosted pill as-is, its
    backdrop is an opaque tile sitting on translucent glass -- which is the
    seam that made the first version look pasted on. Luminance becomes alpha,
    so the strokes survive and the glass shows through everywhere else. The
    lift keeps the mid-grey arc of the C from disappearing entirely.
    """
    out = im.convert("RGBA")
    px = out.load()
    for y in range(out.height):
        for x in range(out.width):
            r, g, b, _ = px[x, y]
            luma = 0.299 * r + 0.587 * g + 0.114 * b
            px[x, y] = (r, g, b, int(min(255.0, luma * 1.55)))
    return out


def premultiplied(im: Image.Image) -> bytes:
    """BGRA with the colour channels pre-scaled by alpha.

    The format both CreateBitmap (tray) and UpdateLayeredWindow (overlay) want.
    Hand them straight alpha and semi-transparent edges come out too bright.
    """
    raw = bytearray()
    px = im.load()
    for y in range(im.height):
        for x in range(im.width):
            r, g, b, a = px[x, y]
            f = a / 255.0
            raw += bytes((int(b * f), int(g * f), int(r * f), a))
    return bytes(raw)


def _b64_block(data: bytes) -> str:
    return "\n".join(textwrap.wrap(base64.b64encode(data).decode("ascii"), 72))


def write_tray_data(mark: Image.Image, path: Path) -> None:
    """Emit the tray and overlay logo bitmaps as premultiplied BGRA, base64'd."""
    # The tray icon keeps the logo's own dark tile: it is a 16px badge on a
    # taskbar, where a keyed glyph would vanish into the background.
    tray = rounded(mark.resize((16, 16), Image.LANCZOS))

    body = [
        '"""Generated by packaging/make_icon.py from logo.png. Do not edit.',
        "",
        "The VG Vox monogram as premultiplied BGRA, the pixel format both",
        "CreateBitmap (tray.py) and UpdateLayeredWindow (overlay.py) take.",
        "Embedded as bytes so neither needs an image library at runtime, and so",
        "there is no asset to go missing inside a one-file exe.",
        '"""',
        "",
        "import base64",
        "",
        "SIZE = 16",
        "",
        'LOGO_BGRA = base64.b64decode(\n    """',
        _b64_block(premultiplied(tray)),
        '    """\n)',
        "",
        "# size -> premultiplied BGRA, background keyed out for the glass pill.",
        "OVERLAY_MARKS = {",
    ]

    for size in OVERLAY_MARKS:
        art = keyed(mark.resize((size, size), Image.LANCZOS))
        body.append(f'    {size}: base64.b64decode(\n        """')
        body.append(_b64_block(premultiplied(art)))
        body.append('        """\n    ),')

    body.append("}")
    body.append("")
    path.write_text("\n".join(body) + "\n", encoding="utf-8")


def main() -> int:
    if not LOGO.exists():
        raise SystemExit(f"no logo at {LOGO}")

    logo = Image.open(LOGO).convert("RGBA")
    mark = logo.crop(monogram_box(logo))
    full = squared(logo)

    print(f"logo     : {logo.size[0]}x{logo.size[1]}")
    print(f"monogram : {monogram_box(logo)}")

    images = [rounded(full.resize((s, s), Image.LANCZOS)) for s in FULL_SIZES]
    images += [rounded(mark.resize((s, s), Image.LANCZOS)) for s in MARK_SIZES]

    write_ico(images, ICO_OUT)
    print(f"wrote    : {ICO_OUT.relative_to(ROOT)}  "
          f"({ICO_OUT.stat().st_size / 1024:.1f} KB, "
          f"{FULL_SIZES + MARK_SIZES})")

    write_tray_data(mark, TRAY_OUT)
    print(f"wrote    : {TRAY_OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
