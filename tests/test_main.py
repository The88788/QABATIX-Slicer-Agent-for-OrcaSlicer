import hashlib
import json
import re
import sys
from pathlib import Path

from fake_profiles import KOBRA, build as build_profiles
from qabatix_slicer.__main__ import main

FAKE = str(Path(__file__).with_name("fake_orca.py")).replace("\\", "/")
PY = sys.executable.replace("\\", "/")


def write_config(tmp_path) -> Path:
    build_profiles(tmp_path / "profiles")
    path = tmp_path / "config.toml"
    path.write_text(
        f'api_key_sha256 = "{"0" * 64}"\n'
        f'slicer_command = ["{PY}", "{FAKE}"]\n'
        f'system_profiles_dir = "{(tmp_path / "profiles").as_posix()}"\nwork_dir = "{(tmp_path / "work").as_posix()}"\n',
        encoding="utf-8",
    )
    return path


def test_new_key_prints_key_and_hash(capsys):
    assert main(["--new-key"]) == 0
    out = capsys.readouterr().out
    key = re.search(r"qsl_[0-9a-f]{64}", out).group(0)
    assert f'api_key_sha256 = "{hashlib.sha256(key.encode()).hexdigest()}"' in out


def test_check(tmp_path, capsys):
    assert main(["--config", str(write_config(tmp_path)), "--check"]) == 0
    out = capsys.readouterr().out
    assert "OrcaSlicer 2.3.1" in out
    assert "принтеров: 2" in out


def test_profiles_list(tmp_path, capsys):
    cfg = str(write_config(tmp_path))
    assert main(["--config", cfg, "--profiles"]) == 0
    assert KOBRA in capsys.readouterr().out
    assert main(["--config", cfg, "--profiles", KOBRA]) == 0
    out = capsys.readouterr().out
    assert f"0.20mm Standard @{KOBRA}" in out and f"Anycubic PLA @{KOBRA}" in out


def test_profiles_unknown_machine(tmp_path, capsys):
    assert main(["--config", str(write_config(tmp_path)), "--profiles", "нет"]) == 1
    assert "Неизвестный принтер" in capsys.readouterr().err


def test_slice_file(tmp_path, capsys):
    src = tmp_path / "model.3mf"
    src.write_bytes(b"PK\x03\x04 model")
    out = tmp_path / "result.gcode.3mf"
    code = main(["--config", str(write_config(tmp_path)), "--slice-file", str(src), "--out", str(out),
                 "--machine", KOBRA, "--process", f"0.20mm Standard @{KOBRA}", "--filament", f"Anycubic PLA @{KOBRA}"])
    assert code == 0
    assert out.is_file()
    text = capsys.readouterr().out
    data = json.loads(text[text.index("{"):])
    assert data["seconds"] == 4200


def test_slice_file_bad_profile(tmp_path, capsys):
    src = tmp_path / "model.3mf"
    src.write_bytes(b"PK\x03\x04 model")
    code = main(["--config", str(write_config(tmp_path)), "--slice-file", str(src), "--machine", KOBRA,
                 "--process", "нет", "--filament", f"Anycubic PLA @{KOBRA}"])
    assert code == 1
    assert "Неизвестный профиль печати" in capsys.readouterr().err


def test_bad_config_exit_code(tmp_path, capsys):
    assert main(["--config", str(tmp_path / "none.toml"), "--check"]) == 2
    assert "не найден" in capsys.readouterr().err


def test_slice_file_with_overrides(tmp_path, capsys):
    src = tmp_path / "model.3mf"
    src.write_bytes(b"PK\x03\x04 model")
    out = tmp_path / "result.gcode.3mf"
    code = main(["--config", str(write_config(tmp_path)), "--slice-file", str(src), "--out", str(out),
                 "--machine", KOBRA, "--process", f"0.20mm Standard @{KOBRA}", "--filament", f"Anycubic PLA @{KOBRA}",
                 "--set", "sparse_infill_density=8%", "--set", "enable_support=1"])
    assert code == 0
    import zipfile
    args = zipfile.ZipFile(out).read("Metadata/args.txt").decode("utf-8").split("\n")
    process_path = args[args.index("--load-settings") + 1].split(";")[1]
    # профиль печати удалён вместе с временным каталогом — проверяем по выводу
    text = capsys.readouterr().out
    assert "sparse_infill_density = 8%" in text
    assert "enable_support = 1" in text
    assert process_path.endswith("process.json")


def test_slice_file_bad_set_format(tmp_path, capsys):
    src = tmp_path / "model.3mf"
    src.write_bytes(b"PK\x03\x04 model")
    code = main(["--config", str(write_config(tmp_path)), "--slice-file", str(src), "--machine", KOBRA,
                 "--process", f"0.20mm Standard @{KOBRA}", "--filament", f"Anycubic PLA @{KOBRA}", "--set", "sparse_infill_density"])
    assert code == 1
    assert "КЛЮЧ=ЗНАЧЕНИЕ" in capsys.readouterr().err


def test_slice_file_unknown_set_key(tmp_path, capsys):
    src = tmp_path / "model.3mf"
    src.write_bytes(b"PK\x03\x04 model")
    code = main(["--config", str(write_config(tmp_path)), "--slice-file", str(src), "--machine", KOBRA,
                 "--process", f"0.20mm Standard @{KOBRA}", "--filament", f"Anycubic PLA @{KOBRA}", "--set", "no_such_key=1"])
    assert code == 1
    assert "no_such_key" in capsys.readouterr().err


def test_slice_file_stl(tmp_path, capsys):
    import fake_stl
    src = tmp_path / "model.stl"
    src.write_bytes(fake_stl.binary(2))
    out = tmp_path / "result.gcode.3mf"
    code = main(["--config", str(write_config(tmp_path)), "--slice-file", str(src), "--out", str(out),
                 "--machine", KOBRA, "--process", f"0.20mm Standard @{KOBRA}", "--filament", f"Anycubic PLA @{KOBRA}"])
    assert code == 0
    assert out.is_file()


def test_inspect_file(tmp_path, capsys):
    import fake_input
    src = fake_input.project(tmp_path / "set.3mf")
    assert main(["--config", str(write_config(tmp_path)), "--inspect-file", str(src)]) == 0
    text = capsys.readouterr().out
    data = json.loads(text[text.index("{"):])
    assert [o["id"] for o in data["objects"]] == [176, 198, 199, 187]
    assert data["plates"][0]["name"] == "Большие"


def test_slice_file_selected_objects(tmp_path, capsys):
    import zipfile

    import fake_input
    src = fake_input.project(tmp_path / "set.3mf")
    out = tmp_path / "result.gcode.3mf"
    code = main(["--config", str(write_config(tmp_path)), "--slice-file", str(src), "--out", str(out), "--objects", "198,199",
                 "--machine", KOBRA, "--process", f"0.20mm Standard @{KOBRA}", "--filament", f"Anycubic PLA @{KOBRA}"])
    assert code == 0
    args = zipfile.ZipFile(out).read("Metadata/args.txt").decode().split("\n")
    assert args[args.index("--skip-objects") + 1] == "176"
    assert args[args.index("--slice") + 1] == "1"


def test_slice_file_bad_objects(tmp_path, capsys):
    import fake_input
    src = fake_input.project(tmp_path / "set.3mf")
    code = main(["--config", str(write_config(tmp_path)), "--slice-file", str(src), "--objects", "176,187",
                 "--machine", KOBRA, "--process", f"0.20mm Standard @{KOBRA}", "--filament", f"Anycubic PLA @{KOBRA}"])
    assert code == 1
    assert "разных столах" in capsys.readouterr().err
