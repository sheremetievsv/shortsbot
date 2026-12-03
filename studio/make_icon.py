"""Генерирует studio/icon.ico и studio/ui/icon.png (без внешних зависимостей, кроме numpy)."""
import struct
import zlib
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent


def render(size, ss=4):
    n = size * ss
    y, x = np.mgrid[0:n, 0:n].astype(np.float32) / n  # 0..1
    rgba = np.zeros((n, n, 4), np.float32)

    def rounded(x0, y0, x1, y1, r):
        cx = np.clip(x, x0 + r, x1 - r)
        cy = np.clip(y, y0 + r, y1 - r)
        return ((x - cx) ** 2 + (y - cy) ** 2 <= r * r) & (x >= x0) & (x <= x1) & (y >= y0) & (y <= y1)

    # фон: скруглённый квадрат с диагональным градиентом (фиолетовый -> розовый)
    t = np.clip((x + y) / 2, 0, 1)[..., None]
    c1 = np.array([0.42, 0.33, 1.0])
    c2 = np.array([1.0, 0.30, 0.55])
    grad = c1 * (1 - t) + c2 * t
    bg = rounded(0.04, 0.04, 0.96, 0.96, 0.22)
    rgba[bg, :3] = grad[bg]
    rgba[bg, 3] = 1
    # «телефон» 9:16
    phone = rounded(0.31, 0.16, 0.69, 0.84, 0.07)
    rgba[phone, :3] = 1
    rgba[phone, 3] = 1
    # треугольник play внутри телефона, цвет градиента
    ax, ay, bx, by, cx_, cy_ = 0.44, 0.38, 0.44, 0.62, 0.60, 0.50

    def side(px, py, qx, qy):
        return (x - qx) * (py - qy) - (px - qx) * (y - qy)

    d1, d2, d3 = side(ax, ay, bx, by), side(bx, by, cx_, cy_), side(cx_, cy_, ax, ay)
    tri = ~(((d1 < 0) | (d2 < 0) | (d3 < 0)) & ((d1 > 0) | (d2 > 0) | (d3 > 0)))
    rgba[tri, :3] = grad[tri]
    # даунсэмплинг (сглаживание)
    img = rgba.reshape(size, ss, size, ss, 4).mean(axis=(1, 3))
    a = img[..., 3:4]
    rgb = np.where(a > 0, img[..., :3] / np.maximum(a, 1e-6), 0)
    out = np.concatenate([rgb, a], axis=2)
    return (np.clip(out, 0, 1) * 255 + 0.5).astype(np.uint8)


def png_bytes(arr):
    h, w, _ = arr.shape
    raw = b"".join(b"\x00" + arr[i].tobytes() for i in range(h))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def main():
    sizes = [256, 64, 48, 32, 24, 16]
    pngs = [png_bytes(render(s)) for s in sizes]
    header = struct.pack("<HHH", 0, 1, len(sizes))
    offset = 6 + 16 * len(sizes)
    entries = b""
    for s, data in zip(sizes, pngs):
        entries += struct.pack("<BBBBHHII", s % 256, s % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    (HERE / "icon.ico").write_bytes(header + entries + b"".join(pngs))
    (HERE / "ui").mkdir(exist_ok=True)
    (HERE / "ui" / "icon.png").write_bytes(pngs[1])
    print("ok", HERE / "icon.ico")


if __name__ == "__main__":
    main()
