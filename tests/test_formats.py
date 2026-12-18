import fake_stl
from qabatix_slicer.formats import detect


def test_3mf():
    assert detect(b"PK\x03\x04 model", 100) == "3mf"


def test_binary_stl():
    data = fake_stl.binary(3)
    assert detect(data[:1024], len(data)) == "stl"


def test_binary_stl_with_solid_header():
    data = fake_stl.binary(2, header=b"solid exported by CAD")
    assert detect(data[:1024], len(data)) == "stl"


def test_ascii_stl():
    data = fake_stl.ascii_stl()
    assert detect(data[:1024], len(data)) == "stl"


def test_unknown():
    assert detect(b"solid cube", 10) is None
    assert detect(b"\x00" * 100, 100) is None
    data = fake_stl.binary(2)
    assert detect(data[:1024], len(data) + 7) is None  # размер не сходится с числом треугольников
