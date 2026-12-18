import pytest

from fake_3mf import build
from qabatix_slicer.analysis import AnalysisError, analyze


@pytest.fixture
def result(tmp_path):
    return analyze(build(tmp_path / "r.gcode.3mf"))


def test_header_and_total_time(result):
    assert result["slicer"] == "OrcaSlicer 2.5.3"
    assert result["seconds"] == 4200


def test_slots_from_slicer_with_support(result):
    p1 = result["plates"][0]
    assert p1["index"] == 1 and p1["seconds"] == 3600
    assert p1["slots"] == [
        {"slot": 1, "type": "PLA", "color": "#ffffff", "grams": 10.0, "support_grams": 1.0},
        {"slot": 2, "type": "PLA", "color": "#ff0000", "grams": 2.0, "support_grams": 0.0},
    ]


def test_objects_and_other(result):
    p1 = result["plates"][0]
    assert p1["objects"] == [
        {"name": "Кубик", "grams_by_slot": {"1": 4.0, "2": 1.0}, "support_by_slot": {"1": 1.0, "2": 0.0}},
        {"name": "Шар", "grams_by_slot": {"1": 4.0}, "support_by_slot": {"1": 0.0}},
    ]
    assert p1["other_by_slot"] == {"1": 2.0, "2": 1.0}


def test_klipper_labels_and_relative_extrusion(result):
    p2 = result["plates"][1]
    assert p2["seconds"] == 600
    assert p2["slots"] == [{"slot": 1, "type": "PETG", "color": "#000000", "grams": 0.8, "support_grams": 0.0}]
    # подача: юбка 2, объект 6+1 = 7 → всего 9; откат E-1 не считается
    assert p2["objects"] == [{"name": "Gear_id_0_copy_0", "grams_by_slot": {"1": 0.622}, "support_by_slot": {"1": 0.0}}]
    assert p2["other_by_slot"] == {"1": 0.178}


def test_without_gcode_support_and_objects_unknown(tmp_path):
    r = analyze(build(tmp_path / "r.3mf", with_gcode=False))
    p1 = r["plates"][0]
    assert p1["slots"][0]["support_grams"] is None
    assert p1["objects"] == []
    assert p1["other_by_slot"] is None


def test_broken_file(tmp_path):
    bad = tmp_path / "bad.3mf"
    bad.write_bytes(b"not a zip")
    with pytest.raises(AnalysisError):
        analyze(bad)


def test_no_slice_info(tmp_path):
    import zipfile

    path = tmp_path / "x.3mf"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("3D/3dmodel.model", "<model/>")
    with pytest.raises(AnalysisError, match="нет данных нарезки"):
        analyze(path)


def test_exact_from_slicer_statistics(tmp_path):
    from fake_3mf import build_exact

    r = analyze(build_exact(tmp_path / "r.gcode.3mf"))
    assert r["seconds"] == 3551
    p = r["plates"][0]
    assert p["exact"] is True
    assert p["seconds"] == 3551
    assert p["slots"] == [
        {"slot": 1, "type": "PLA", "color": "#ffffff", "grams": 10.5, "model_grams": 8.0, "support_grams": 1.5,
         "prime_tower_grams": 0.7, "flush_grams": 0.3},
        {"slot": 2, "type": "PLA", "color": "#ff0000", "grams": 1.25, "model_grams": 1.0, "support_grams": 0.0,
         "prime_tower_grams": 0.25, "flush_grams": 0.0},
    ]
    assert p["other_by_slot"] == {"1": 1.0, "2": 0.25}
    assert p["objects"] == [
        {"id": 8, "name": "Кубик", "copy": 0, "grams": 4.25, "support_grams": 1.5, "pos": [0.05, 0.05],
         "grams_by_slot": {"1": 3.15, "2": 1.25}, "support_by_slot": {"1": 0.0, "2": 0.0}},
        {"id": 9, "name": "Кубик", "copy": 1, "grams": 2.0, "support_grams": 0.0, "pos": [0.25, 0.05],
         "grams_by_slot": {"1": 2.1}, "support_by_slot": {"1": 0.0}},
        {"id": 12, "name": "Шар", "copy": 0, "grams": 3.0, "support_grams": 0.0, "pos": [0.5, 0.5],
         "grams_by_slot": {"1": 3.15}, "support_by_slot": {"1": 0.0}},
    ]


PURGE = """; FLUSH_START
;;; G1 Z5 F1800
;;; G1 E5 F300
;;; G1 E-33 F600
T{tool}
;;; G1 E13 F1200
;;; M400 P1000
; 1 + 0
;;; M400 P2000
;;; G1 E{mm} F300
;;; G1 E-2 F1200
;;; G1 E2 F1800
; FLUSH_END
"""


def _with_purge(path, flush):
    """Нарезка со сменами цвета 1→2→1, промывка — строками «;;;», которых слайсер не считает."""
    import json
    import zipfile

    import fake_3mf

    stats = json.loads(json.dumps(fake_3mf.EXACT_STATISTICS))
    for f in stats["summary"]["filaments"]:
        f["length"] = f["weight"] * 100  # 0,01 г в мм
        f["flush"]["weight"] = flush
    info = fake_3mf.SLICE_INFO_HEAD + fake_3mf.plate_xml(1, 3600, [(1, "PLA", "#FFFFFF", 10.5), (2, "PLA", "#FF0000", 1.25)]) + "</config>\n"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Metadata/slice_info.config", info)
        z.writestr("Metadata/plate_1.gcode", "M83\nT0\nG1 X1 Y1 E30\n" + PURGE.format(tool=1, mm=40) + "G1 X1 Y2 E10\n" + PURGE.format(tool=0, mm=200))
        z.writestr("Metadata/plate_1.statistics.json", json.dumps(stats))
    return analyze(path)["plates"][0]


def test_hidden_purge_is_added_to_slots_and_time(tmp_path):
    p = _with_purge(tmp_path / "r.gcode.3mf", 0)
    s1, s2 = p["slots"]
    assert (s1["flush_grams"], s1["grams"]) == (2.0, 12.5)  # 200 мм нового цвета
    assert (s2["flush_grams"], s2["grams"]) == (0.4, 1.65)
    assert p["other_by_slot"] == {"1": 2.7, "2": 0.65}
    assert p["color_changes"] == 2
    # на смену: 1 + 3,3 с (подача до T), 0,65 + 1 + 2 с, промывка 8 или 40 с, откат 0,1 + 0,067 с
    assert p["color_change_seconds"] == round(2 * (1 + 3.3 + 0.65 + 3 + 0.1 + 0.0667) + 48)
    assert p["seconds"] == 3551 + p["color_change_seconds"]


def test_purge_counted_by_slicer_is_not_added_twice(tmp_path):
    p = _with_purge(tmp_path / "r.gcode.3mf", 0.3)
    assert [s["grams"] for s in p["slots"]] == [10.5, 1.25]
    assert p["seconds"] == 3551 and p["color_change_seconds"] == 0 and p["color_changes"] == 2
