"""Положение моделей на картинке «вид сверху» (Metadata/pick_N.png из 3MF OrcaSlicer или Bambu Studio).

Слайсер заливает каждую модель цветом её номера: R + G·256 + B·65536 = identify_id, фон прозрачный.
Камера та же, что у top_N.png, поэтому центр модели здесь — её место на виде сверху.
Только стандартная библиотека: PNG 8 бит, RGB или RGBA, без чересстрочности.
"""

from __future__ import annotations

import struct
import zlib

_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class PngError(Exception):
    """Картинку не удалось разобрать."""


def object_centers(data: bytes) -> dict[int, list[float]]:
    """{номер модели: [x, y]} — центр модели в долях ширины и высоты картинки (0…1)."""
    width, height, bpp, rows = _decode(data)
    count: dict[int, int] = {}
    sum_x: dict[int, int] = {}
    sum_y: dict[int, int] = {}
    for y, row in enumerate(rows):
        for x in range(width):
            p = row[x * bpp:x * bpp + bpp]
            if bpp == 4 and p[3] == 0:
                continue
            ident = p[0] | (p[1] << 8) | (p[2] << 16)
            if ident in (0, 0xFFFFFF):  # фон
                continue
            count[ident] = count.get(ident, 0) + 1
            sum_x[ident] = sum_x.get(ident, 0) + x
            sum_y[ident] = sum_y.get(ident, 0) + y
    return {
        ident: [round((sum_x[ident] / n + 0.5) / width, 3), round((sum_y[ident] / n + 0.5) / height, 3)]
        for ident, n in sorted(count.items())
    }


def _decode(data: bytes) -> tuple[int, int, int, list[bytes]]:
    if not data.startswith(_SIGNATURE):
        raise PngError("Не PNG.")
    pos, idat, header = 8, bytearray(), None
    try:
        while pos < len(data):
            length, kind = struct.unpack(">I4s", data[pos:pos + 8])
            body = data[pos + 8:pos + 8 + length]
            pos += 12 + length
            if kind == b"IHDR":
                header = struct.unpack(">IIBBBBB", body)
            elif kind == b"IDAT":
                idat += body
            elif kind == b"IEND":
                break
        if header is None:
            raise PngError("В PNG нет заголовка.")
        width, height, depth, color, _, _, interlace = header
        if depth != 8 or color not in (2, 6) or interlace:
            raise PngError("Неподдерживаемый вид PNG.")
        raw = zlib.decompress(bytes(idat))
    except (struct.error, zlib.error) as e:
        raise PngError(f"PNG повреждён: {e}") from None
    bpp = 3 if color == 2 else 4
    stride = width * bpp
    if len(raw) < height * (stride + 1):
        raise PngError("PNG повреждён: мало данных.")
    rows, prev, i = [], bytearray(stride), 0
    for _ in range(height):
        f = raw[i]
        line = bytearray(raw[i + 1:i + 1 + stride])
        i += stride + 1
        if f == 1:
            for x in range(bpp, stride):
                line[x] = (line[x] + line[x - bpp]) & 255
        elif f == 2:
            for x in range(stride):
                line[x] = (line[x] + prev[x]) & 255
        elif f == 3:
            for x in range(stride):
                left = line[x - bpp] if x >= bpp else 0
                line[x] = (line[x] + (left + prev[x]) // 2) & 255
        elif f == 4:
            for x in range(stride):
                a = line[x - bpp] if x >= bpp else 0
                b = prev[x]
                c = prev[x - bpp] if x >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[x] = (line[x] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        elif f != 0:
            raise PngError("PNG повреждён: неизвестный фильтр строки.")
        rows.append(bytes(line))
        prev = line
    return width, height, bpp, rows
