import pytest

import fake_png
from qabatix_slicer.png import PngError, object_centers


def test_centers_relative_to_image():
    data = fake_png.pick(100, 50, {176: (0, 0, 10, 10), 300: (50, 20, 70, 40)})
    assert object_centers(data) == {176: [0.05, 0.1], 300: [0.6, 0.6]}


def test_unfiltered_rows():
    data = fake_png.pick(20, 20, {7: (10, 10, 20, 20)}, filt=0)
    assert object_centers(data) == {7: [0.75, 0.75]}


def test_not_png():
    with pytest.raises(PngError):
        object_centers(b"not a png")
