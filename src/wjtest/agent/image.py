"""Screenshots as plain RGB buffers: PPM in, PNG out, region statistics. Stdlib only."""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass


@dataclass(frozen=True)
class Rect:
    x: int
    y: int
    w: int
    h: int

    @staticmethod
    def of(d: dict) -> "Rect":
        return Rect(int(d["x"]), int(d["y"]), int(d["w"]), int(d["h"]))

    def offset(self, dx: int, dy: int) -> "Rect":
        return Rect(self.x + dx, self.y + dy, self.w, self.h)

    def intersect(self, o: "Rect") -> "Rect":
        x0, y0 = max(self.x, o.x), max(self.y, o.y)
        x1, y1 = min(self.x + self.w, o.x + o.w), min(self.y + self.h, o.y + o.h)
        return Rect(x0, y0, max(0, x1 - x0), max(0, y1 - y0))

    @property
    def area(self) -> int:
        return max(0, self.w) * max(0, self.h)

    def __str__(self) -> str:
        return f"{self.w}x{self.h}+{self.x}+{self.y}"


class Image:
    """8-bit RGB, rows top to bottom."""

    def __init__(self, width: int, height: int, data: bytes):
        self.width, self.height, self.data = width, height, data

    @staticmethod
    def from_ppm(blob: bytes) -> "Image":
        # P6 header: magic, width, height, maxval, each separated by whitespace (comments allowed).
        fields: list[bytes] = []
        i = 0
        while len(fields) < 4:
            while blob[i:i + 1].isspace():
                i += 1
            if blob[i:i + 1] == b"#":
                while blob[i:i + 1] not in (b"\n", b""):
                    i += 1
                continue
            j = i
            while not blob[j:j + 1].isspace():
                j += 1
            fields.append(blob[i:j])
            i = j
        i += 1  # the single whitespace after maxval
        if fields[0] != b"P6" or int(fields[3]) != 255:
            raise ValueError(f"unsupported PPM ({fields[0]!r}, maxval {fields[3]!r})")
        w, h = int(fields[1]), int(fields[2])
        data = blob[i:i + w * h * 3]
        if len(data) != w * h * 3:
            raise ValueError("truncated PPM")
        return Image(w, h, data)

    @staticmethod
    def from_png(blob: bytes) -> "Image":
        """8-bit RGB or RGBA PNG (what GNOME Shell's screenshots are); alpha is dropped."""
        if blob[:8] != b"\x89PNG\r\n\x1a\n":
            raise ValueError("not a PNG")
        i, idat, w, h, ctype = 8, [], 0, 0, 0
        while i < len(blob):
            n = struct.unpack(">I", blob[i:i + 4])[0]
            kind, chunk = blob[i + 4:i + 8], blob[i + 8:i + 8 + n]
            if kind == b"IHDR":
                w, h, depth, ctype, _, _, interlace = struct.unpack(">IIBBBBB", chunk)
                if depth != 8 or ctype not in (2, 6) or interlace:
                    raise ValueError(f"unsupported PNG (depth {depth}, colour type {ctype}, interlace {interlace})")
            elif kind == b"IDAT":
                idat.append(chunk)
            i += 12 + n
        bpp = 3 if ctype == 2 else 4
        raw = zlib.decompress(b"".join(idat))
        stride = w * bpp
        prev = bytearray(stride)
        out = bytearray()
        for y in range(h):
            f = raw[y * (stride + 1)]
            line = bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
            if f == 1:
                for x in range(bpp, stride):
                    line[x] = (line[x] + line[x - bpp]) & 255
            elif f == 2:
                for x in range(stride):
                    line[x] = (line[x] + prev[x]) & 255
            elif f == 3:
                for x in range(stride):
                    left = line[x - bpp] if x >= bpp else 0
                    line[x] = (line[x] + ((left + prev[x]) >> 1)) & 255
            elif f == 4:
                for x in range(stride):
                    a = line[x - bpp] if x >= bpp else 0
                    b = prev[x]
                    c = prev[x - bpp] if x >= bpp else 0
                    p = a + b - c
                    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                    pred = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
                    line[x] = (line[x] + pred) & 255
            prev = line
            if bpp == 3:
                out += line
            else:
                rgb = bytearray(w * 3)
                rgb[0::3], rgb[1::3], rgb[2::3] = line[0::4], line[1::4], line[2::4]
                out += rgb
        return Image(w, h, bytes(out))

    def crop(self, r: Rect) -> "Image":
        r = r.intersect(Rect(0, 0, self.width, self.height))
        rows = []
        stride = self.width * 3
        for y in range(r.y, r.y + r.h):
            start = y * stride + r.x * 3
            rows.append(self.data[start:start + r.w * 3])
        return Image(r.w, r.h, b"".join(rows))

    def scaled(self, factor: float) -> "Image":
        """Smaller (or as it is, factor >= 1), nearest pixel: quick, and text stays sharp enough to read."""
        if factor >= 1:
            return self
        from operator import itemgetter
        w, h = max(1, round(self.width * factor)), max(1, round(self.height * factor))
        cols = [min(self.width - 1, int(x / factor)) for x in range(w)]
        pick = itemgetter(*[c * 3 + k for c in cols for k in range(3)])
        stride, rows = self.width * 3, []
        for y in range(h):
            sy = min(self.height - 1, int(y / factor))
            got = pick(self.data[sy * stride:(sy + 1) * stride])
            rows.append(bytes(got if isinstance(got, tuple) else (got,)))
        return Image(w, h, b"".join(rows))

    def png(self) -> bytes:
        raw = b"".join(b"\x00" + self.data[y * self.width * 3:(y + 1) * self.width * 3] for y in range(self.height))

        def chunk(kind: bytes, payload: bytes) -> bytes:
            return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload))

        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", self.width, self.height, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))

    def save_png(self, path: str) -> None:
        with open(path, "wb") as f:
            f.write(self.png())

    def mean(self) -> float:
        return sum(self.data) / len(self.data) if self.data else 0.0

    def stddev(self) -> float:
        if not self.data:
            return 0.0
        m = self.mean()
        return (sum((v - m) ** 2 for v in self.data[::7]) / len(self.data[::7])) ** 0.5


def diff(a: Image, b: Image) -> float:
    """Mean absolute difference per channel (0..255) of two same-sized images."""
    if (a.width, a.height) != (b.width, b.height):
        raise ValueError(f"size mismatch {a.width}x{a.height} vs {b.width}x{b.height}")
    if not a.data:
        return 0.0
    # bytes -> ints in bulk; sample every pixel (images here are title-bar strips, small).
    total = 0
    for x, y in zip(a.data, b.data):
        total += x - y if x > y else y - x
    return total / len(a.data)


def changed_fraction(a: Image, b: Image, threshold: int = 24) -> float:
    """Share of pixels whose largest channel difference exceeds threshold."""
    if (a.width, a.height) != (b.width, b.height):
        raise ValueError("size mismatch")
    n = a.width * a.height
    if n == 0:
        return 0.0
    da, db = a.data, b.data
    changed = 0
    for i in range(0, n * 3, 3):
        if (abs(da[i] - db[i]) > threshold or abs(da[i + 1] - db[i + 1]) > threshold
                or abs(da[i + 2] - db[i + 2]) > threshold):
            changed += 1
    return changed / n


def changed_cells(a: Image, b: Image, cell: int = 16) -> set[tuple[int, int]]:
    """The cells (column, row of cell-sized squares) where two same-sized pictures differ at all:
    by slices, quick for a whole screen (screenshots are lossless: any change is a change)."""
    if (a.width, a.height) != (b.width, b.height):
        raise ValueError(f"size mismatch {a.width}x{a.height} vs {b.width}x{b.height}")
    stride, out = a.width * 3, set()
    span = cell * 3
    for y in range(a.height):
        ra, rb = a.data[y * stride:(y + 1) * stride], b.data[y * stride:(y + 1) * stride]
        if ra == rb:
            continue
        for cx in range(0, stride, span):
            if ra[cx:cx + span] != rb[cx:cx + span]:
                out.add((cx // span, y // cell))
    return out


def regions(cells: set[tuple[int, int]], cell: int, width: int, height: int) -> list[Rect]:
    """Touching changed cells as rectangles (largest first)."""
    left, out = set(cells), []
    while left:
        stack = [left.pop()]
        x0 = x1 = stack[0][0]
        y0 = y1 = stack[0][1]
        while stack:
            cx, cy = stack.pop()
            x0, x1, y0, y1 = min(x0, cx), max(x1, cx), min(y0, cy), max(y1, cy)
            for n in ((cx + dx, cy + dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1)):
                if n in left:
                    left.remove(n)
                    stack.append(n)
        x, y = x0 * cell, y0 * cell
        out.append(Rect(x, y, min(width, (x1 + 1) * cell) - x, min(height, (y1 + 1) * cell) - y))
    return sorted(out, key=lambda r: -r.area)


def marked(b: Image, rects: list[Rect]) -> Image:
    """b with each rectangle outlined in red (2 pixels)."""
    data, stride = bytearray(b.data), b.width * 3
    red = b"\xff\x00\x00"
    for r in rects:
        x0, y0, x1, y1 = r.x, r.y, min(b.width, r.x + r.w) - 1, min(b.height, r.y + r.h) - 1
        for t in range(2):
            for y in (y0 + t, y1 - t):
                if 0 <= y < b.height:
                    data[y * stride + x0 * 3:y * stride + (x1 + 1) * 3] = red * (x1 - x0 + 1)
            for y in range(y0, y1 + 1):
                for x in (x0 + t, x1 - t):
                    if 0 <= x < b.width:
                        data[y * stride + x * 3:y * stride + x * 3 + 3] = red
    return Image(b.width, b.height, bytes(data))
