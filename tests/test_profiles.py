import json

import pytest

from fake_profiles import KOBRA, build
from qabatix_slicer.profiles import cli_safe, ProfileError, ProfileLibrary


@pytest.fixture
def lib(tmp_path):
    return ProfileLibrary(build(tmp_path / "profiles"))


def test_machines_only_instantiated(lib):
    assert lib.machines() == [
        {"name": "Anycubic Kobra 3 0.4 nozzle", "vendor": "Anycubic", "model": "Anycubic Kobra 3", "nozzle": ""},
        {"name": KOBRA, "vendor": "Anycubic", "model": "Anycubic Kobra X", "nozzle": "0.4"},
    ]


def test_for_machine_lists_compatible(lib):
    data = lib.for_machine(KOBRA)
    assert data["machine"] == KOBRA
    assert data["processes"] == [{"name": f"0.12mm Fine @{KOBRA}"}, {"name": f"0.20mm Standard @{KOBRA}"},
                                 {"name": f"0.28mm Draft @{KOBRA}"}]
    assert data["filaments"] == [
        {"name": f"Anycubic PLA @{KOBRA}", "type": "PLA", "vendor": "Anycubic", "specific": True},
        {"name": "Generic PETG @System", "type": "PETG", "vendor": "OrcaFilamentLibrary", "specific": False},
    ]


def test_for_unknown_machine(lib):
    with pytest.raises(ProfileError, match="Неизвестный принтер"):
        lib.for_machine("Kobra Y")


def test_resolve_flattens_inheritance_in_same_vendor(lib):
    p = lib.resolve("machine", KOBRA)
    assert p["gcode_flavor"] == "klipper"
    assert p["printable_height"] == "250"  # от Anycubic/fdm_machine_common, не от Creality
    assert "inherits" not in p
    assert p["name"] == KOBRA and p["type"] == "machine"


def test_resolve_chain_through_filament_library(lib):
    f = lib.resolve("filament", f"Anycubic PLA @{KOBRA}")
    assert f["filament_density"] == ["1.24"]
    assert f["filament_vendor"] == ["Anycubic"]
    assert f["filament_type"] == ["PLA"]


def test_resolve_two_levels(lib):
    p = lib.resolve("process", f"0.12mm Fine @{KOBRA}")
    assert p["layer_height"] == "0.12"
    assert p["sparse_infill_density"] == "15%"


def test_base_profiles_are_not_selectable(lib):
    with pytest.raises(ProfileError):
        lib.resolve("process", "fdm_process_common")


def test_counts(lib):
    assert lib.counts() == {"machines": 2, "processes": 5, "filaments": 3}


def test_write_job_profiles(lib, tmp_path):
    m, p, fs = lib.write_job_profiles(tmp_path / "job", KOBRA, f"0.20mm Standard @{KOBRA}",
                                      [f"Anycubic PLA @{KOBRA}", "Generic PETG @System"], {"sparse_infill_density": "20%"})
    assert json.loads(m.read_text(encoding="utf-8"))["gcode_flavor"] == "klipper"
    proc = json.loads(p.read_text(encoding="utf-8"))
    assert proc["sparse_infill_density"] == "20%"
    assert [json.loads(f.read_text(encoding="utf-8"))["filament_type"] for f in fs] == [["PLA"], ["PETG"]]
    assert len({f.name for f in fs}) == 2


def test_incompatible_process(lib, tmp_path):
    with pytest.raises(ProfileError, match="не подходит к принтеру"):
        lib.write_job_profiles(tmp_path / "j", KOBRA, "0.20mm Standard @Anycubic Kobra 3", [f"Anycubic PLA @{KOBRA}"], {})


def test_incompatible_filament(lib, tmp_path):
    with pytest.raises(ProfileError, match="не подходит к принтеру"):
        lib.write_job_profiles(tmp_path / "j", KOBRA, f"0.20mm Standard @{KOBRA}", ["Anycubic PLA @Anycubic Kobra 3"], {})


def test_no_filaments(lib, tmp_path):
    with pytest.raises(ProfileError, match="пластик"):
        lib.write_job_profiles(tmp_path / "j", KOBRA, f"0.20mm Standard @{KOBRA}", [], {})


def test_unknown_override_key(lib, tmp_path):
    with pytest.raises(ProfileError, match="nonexistent_key"):
        lib.write_job_profiles(tmp_path / "j", KOBRA, f"0.20mm Standard @{KOBRA}", [f"Anycubic PLA @{KOBRA}"], {"nonexistent_key": "1"})


def test_missing_profiles_dir_is_empty(tmp_path):
    assert ProfileLibrary(tmp_path / "none").machines() == []


def test_condition_only_profile_is_not_offered(lib):
    names = [p["name"] for p in lib.for_machine(KOBRA)["processes"]]
    assert "0.05mm DETAIL @CORE One 0.25" not in names


def test_condition_only_profile_rejected_in_job(lib, tmp_path):
    with pytest.raises(ProfileError, match="не подходит к принтеру"):
        lib.write_job_profiles(tmp_path / "j", KOBRA, "0.05mm DETAIL @CORE One 0.25", [f"Anycubic PLA @{KOBRA}"], {})


def test_bom_file_is_read(lib):
    assert lib.resolve("process", f"0.28mm Draft @{KOBRA}")["layer_height"] == "0.2"


def test_out_of_range_value_is_dropped_for_cli(lib, tmp_path):
    m, _, _ = lib.write_job_profiles(tmp_path / "j", KOBRA, f"0.20mm Standard @{KOBRA}", [f"Anycubic PLA @{KOBRA}"], {})
    data = json.loads(m.read_text(encoding="utf-8"))
    assert "retraction_distances_when_cut" not in data
    assert data["gcode_flavor"] == "klipper"


def test_in_range_and_nil_values_are_kept():
    assert cli_safe({"retraction_distances_when_cut": ["18", "10"]}) == {"retraction_distances_when_cut": ["18", "10"]}
    assert cli_safe({"retraction_distances_when_cut": ["nil"]}) == {"retraction_distances_when_cut": ["nil"]}
    assert cli_safe({"retraction_distances_when_cut": ["18", "5"]}) == {}
