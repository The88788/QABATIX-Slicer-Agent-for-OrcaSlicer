import json
import zipfile

import pytest

import fake_input
import fake_stl
from qabatix_slicer.errors import JobError
from qabatix_slicer.model3mf import clean_project_settings, describe, drop_project_settings, keep_build_items, select


def test_project_file(tmp_path):
    d = describe(fake_input.project(tmp_path / "p.3mf"), "3mf")
    assert d["kind"] == "project"
    assert d["plates"] == [{"index": 1, "name": "Большие"}, {"index": 2, "name": ""}]
    assert d["objects"] == [
        {"id": 176, "name": "Ёлка.stl", "plate": 1, "copy": 0, "slots": [1, 2]},
        {"id": 198, "name": "Звезда", "plate": 1, "copy": 0, "slots": [1]},
        {"id": 199, "name": "Звезда", "plate": 1, "copy": 1, "slots": [1]},
        {"id": 187, "name": "Ствол", "plate": 2, "copy": 0, "slots": [3]},
    ]


def test_plain_file(tmp_path):
    d = describe(fake_input.plain(tmp_path / "m.3mf"), "3mf")
    assert d["kind"] == "plain"
    assert d["plates"] == [{"index": 1, "name": ""}]
    assert d["objects"] == [
        {"id": 1, "name": "Кубик", "plate": 1, "copy": 0, "slots": [1]},
        {"id": 2, "name": "Шар", "plate": 1, "copy": 0, "slots": [1]},
        {"id": 3, "name": "Кубик", "plate": 1, "copy": 1, "slots": [1]},
    ]


def test_stl(tmp_path):
    path = tmp_path / "m.stl"
    path.write_bytes(fake_stl.binary(2))
    d = describe(path, "stl")
    assert d == {"kind": "stl", "plates": [{"index": 1, "name": ""}],
                 "objects": [{"id": 1, "name": "STL", "plate": 1, "copy": 0, "slots": [1]}]}


def test_broken_3mf(tmp_path):
    path = tmp_path / "b.3mf"
    path.write_bytes(b"PK\x03\x04 broken")
    with pytest.raises(JobError, match="повреждён"):
        describe(path, "3mf")


def test_select_skips_other_objects_of_plate(tmp_path):
    d = describe(fake_input.project(tmp_path / "p.3mf"), "3mf")
    assert select(d, [198, 199]) == {"plate": 1, "keep": [198, 199], "skip": [176]}
    assert select(d, [187]) == {"plate": 2, "keep": [187], "skip": []}


def test_select_errors(tmp_path):
    d = describe(fake_input.project(tmp_path / "p.3mf"), "3mf")
    with pytest.raises(JobError, match="Нет модели"):
        select(d, [5])
    with pytest.raises(JobError, match="разных столах"):
        select(d, [176, 187])
    with pytest.raises(JobError, match="Не выбрано"):
        select(d, [])


def test_select_stl_only_itself(tmp_path):
    path = tmp_path / "m.stl"
    path.write_bytes(fake_stl.binary(2))
    d = describe(path, "stl")
    assert select(d, [1]) == {"plate": 1, "keep": [1], "skip": []}


def test_keep_build_items(tmp_path):
    src = fake_input.plain(tmp_path / "m.3mf")
    dst = tmp_path / "out.3mf"
    keep_build_items(src, dst, [2, 3])
    d = describe(dst, "3mf")
    assert [(o["name"], o["copy"]) for o in d["objects"]] == [("Шар", 0), ("Кубик", 0)]
    with zipfile.ZipFile(dst) as z:
        model = z.read("3D/3dmodel.model").decode()
        assert "[Content_Types].xml" in z.namelist()
    assert 'transform="1 0 0 0 1 0 0 0 1 50 50 0"' in model and "10 10 0" not in model
    assert model.count("<vertex ") == 6  # сетки моделей не тронуты


PROJECT = "Metadata/project_settings.config"


def test_clean_project_settings_removes_rejected_values(tmp_path):
    src = fake_input.project(tmp_path / "p.3mf")
    before = describe(src, "3mf")
    with zipfile.ZipFile(src, "a") as z:
        z.writestr(PROJECT, json.dumps({"retraction_distances_when_cut": ["0"], "printer_model": "Принтер"}, ensure_ascii=False))
    assert clean_project_settings(src) is True
    with zipfile.ZipFile(src) as z:
        assert z.testzip() is None
        assert z.namelist().count(PROJECT) == 1
        assert json.loads(z.read(PROJECT)) == {"printer_model": "Принтер"}
    assert describe(src, "3mf") == before
    assert clean_project_settings(src) is False


def test_clean_project_settings_leaves_good_and_broken_files(tmp_path):
    good = fake_input.project(tmp_path / "p.3mf")
    with zipfile.ZipFile(good, "a") as z:
        z.writestr(PROJECT, json.dumps({"retraction_distances_when_cut": ["18"]}))
    plain = fake_input.plain(tmp_path / "m.3mf")
    broken = tmp_path / "b.3mf"
    broken.write_bytes(b"PK\x03\x04 broken")
    for path in (good, plain, broken):
        data = path.read_bytes()
        assert clean_project_settings(path) is False
        assert path.read_bytes() == data


def test_drop_project_settings(tmp_path):
    src = fake_input.project(tmp_path / "p.3mf")
    with zipfile.ZipFile(src, "a") as z:
        z.writestr(PROJECT, "{}")
    before = describe(src, "3mf")
    drop_project_settings(src)
    with zipfile.ZipFile(src) as z:
        assert PROJECT not in z.namelist() and z.testzip() is None
    assert describe(src, "3mf") == before
