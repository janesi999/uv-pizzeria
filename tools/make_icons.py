"""Vygeneruje ikony aplikácie (PNG) bez externých knižníc: python tools/make_icons.py

Motív: pizza na červenom pozadí. Kreslí sa s vyhladením hrán (supersampling 4×4).
"""
import math
import struct
import zlib
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "app" / "static" / "icons"

BG = (179, 38, 30)
CRUST = (233, 176, 82)
SAUCE = (214, 64, 44)
CHEESE = (248, 226, 160)
BASIL = (60, 140, 64)
OLIVE = (40, 32, 30)


def scene(x: float, y: float, scale: float) -> tuple[int, int, int]:
    """x, y v rozsahu 0..1; scale = veľkosť pizze (menšia pri maskable ikone)."""
    cx, cy = x - .5, y - .5
    r = math.hypot(cx, cy) / scale
    if r > .40:
        return BG
    if r > .335:
        return CRUST
    ang = math.atan2(cy, cx)
    # rezy pizze
    for k in range(6):
        a = k * math.pi / 3 + math.pi / 6
        d = abs(math.sin(ang - a)) * r
        if d < .006 and math.cos(ang - a) > 0:
            return CRUST
    px, py = cx / scale, cy / scale
    for (bx, by, br, col) in TOPPINGS:
        if (px - bx) ** 2 + (py - by) ** 2 < br * br:
            return col
    return SAUCE


TOPPINGS = []
for i in range(7):  # syr
    a = i * 2 * math.pi / 7 + .3
    TOPPINGS.append((.19 * math.cos(a), .19 * math.sin(a), .065, CHEESE))
TOPPINGS.append((0, 0, .075, CHEESE))
for i in range(5):  # bazalka
    a = i * 2 * math.pi / 5 + 1.0
    TOPPINGS.append((.11 * math.cos(a), .11 * math.sin(a), .03, BASIL))
for i in range(6):  # olivy
    a = i * 2 * math.pi / 6 + .7
    TOPPINGS.append((.27 * math.cos(a), .27 * math.sin(a), .022, OLIVE))


def render(size: int, scale: float) -> bytes:
    ss = 4
    rows = []
    for j in range(size):
        row = bytearray([0])
        for i in range(size):
            acc = [0, 0, 0]
            for sj in range(ss):
                for si in range(ss):
                    c = scene((i + (si + .5) / ss) / size, (j + (sj + .5) / ss) / size, scale)
                    acc[0] += c[0]; acc[1] += c[1]; acc[2] += c[2]
            row += bytes(v // (ss * ss) for v in acc)
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    for name, size, scale in [("icon-192.png", 192, 1.0), ("icon-512.png", 512, 1.0),
                              ("apple-touch-icon.png", 180, 1.0), ("icon-maskable-512.png", 512, .8)]:
        (OUT / name).write_bytes(render(size, scale))
        print("✔", OUT / name)
