"""Маленькие STL для тестов: двоичный и текстовый."""
import struct

TRIANGLE = ((0, 0, 0), (10, 0, 0), (0, 10, 0))


def binary(count: int = 2, header: bytes = b"binary stl") -> bytes:
    out = header.ljust(80, b" ")[:80] + struct.pack("<I", count)
    for _ in range(count):
        out += struct.pack("<3f", 0, 0, 1)
        for v in TRIANGLE:
            out += struct.pack("<3f", *v)
        out += b"\x00\x00"
    return out


def ascii_stl() -> bytes:
    verts = "".join(f"      vertex {x} {y} {z}\n" for x, y, z in TRIANGLE)
    return (f"solid cube\n  facet normal 0 0 1\n    outer loop\n{verts}    endloop\n  endfacet\nendsolid cube\n").encode()
