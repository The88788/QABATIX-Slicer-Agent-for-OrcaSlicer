"""Определение формата модели по содержимому: имя файла от клиента не используется."""
from __future__ import annotations

import struct

HEAD_BYTES = 1024


def detect(head: bytes, size: int) -> str | None:
    """«3mf», «stl» или None. head — первые байты файла (до HEAD_BYTES), size — полный размер."""
    if head[:4] == b"PK\x03\x04":
        return "3mf"
    # Двоичный STL: 80 байт заголовка, число треугольников, по 50 байт на треугольник.
    # Проверяется первым: заголовок двоичного STL тоже может начинаться со «solid».
    if size >= 84 and len(head) >= 84:
        count = struct.unpack_from("<I", head, 80)[0]
        if count > 0 and size == 84 + 50 * count:
            return "stl"
    text = head.lstrip()
    if text[:5].lower() == b"solid" and b"facet" in text:
        return "stl"
    return None
