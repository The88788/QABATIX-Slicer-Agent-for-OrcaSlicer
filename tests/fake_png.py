"""PNG для тестов: картинка «вид сверху» с моделями, залитыми цветом их номера."""
import struct
import zlib


def _chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)


def pick(width: int, height: int, boxes: dict[int, tuple[int, int, int, int]], filt: int = 1) -> bytes:
    """boxes: {id: (x0, y0, x1, y1)} — прямоугольники модели (x1, y1 не включительно). RGBA, фон прозрачный."""
    rows = []
    for y in range(height):
        line = bytearray()
        for x in range(width):
            px = b"\x00\x00\x00\x00"
            for ident, (x0, y0, x1, y1) in boxes.items():
                if x0 <= x < x1 and y0 <= y < y1:
                    px = bytes((ident & 255, (ident >> 8) & 255, (ident >> 16) & 255, 255))
            line += px
        if filt == 1:  # Sub: разность с левым пикселем
            enc = bytearray(line)
            for i in range(len(line) - 1, 3, -1):
                enc[i] = (line[i] - line[i - 4]) & 255
            rows.append(b"\x01" + bytes(enc))
        else:
            rows.append(b"\x00" + bytes(line))
    raw = zlib.compress(b"".join(rows))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", raw) + _chunk(b"IEND", b"")
