import os
import sys
import zipfile
from dataclasses import replace
from pathlib import Path

import pytest

from qabatix_slicer.config import Config
from qabatix_slicer.errors import SliceError
from qabatix_slicer.slicer import (
    parse_progress,
    progress_pipe,
    SliceRequest,
    build_args,
    detect_version,
    log_tail,
    run_inspect,
    run_slicer,
)

FAKE = str(Path(__file__).with_name("fake_orca.py"))


def cfg(tmp_path, **kw) -> Config:
    base = Config(api_key_sha256="0" * 64,
                  slicer_command=[sys.executable, FAKE], work_dir=tmp_path, slice_timeout_seconds=20)
    return replace(base, **kw)


def request(tmp_path, content=b"PK-model", **kw) -> SliceRequest:
    src = tmp_path / "input.3mf"
    src.write_bytes(content)
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    return SliceRequest(input_path=src, out_dir=out, **kw)


def test_build_args_all_plates_with_profiles(tmp_path):
    req = SliceRequest(input_path=Path("/w/input.3mf"), out_dir=Path("/w/out"),
                       machine=Path("/p/machine/M.json"), process=Path("/p/process/P.json"),
                       filaments=[Path("/p/filament/A.json"), Path("/p/filament/B.json")], plate=0)
    args = build_args(cfg(tmp_path, slicer_command=["orca"], extra_args=["--arrange", "1"]), req)
    assert args == [
        "orca", "--slice", "0",
        "--load-settings", f"{Path('/p/machine/M.json')};{Path('/p/process/P.json')}",
        "--load-filaments", f"{Path('/p/filament/A.json')};{Path('/p/filament/B.json')}",
        "--arrange", "1",
        "--export-statistics",
        "--allow-newer-file",
        "--outputdir", str(Path("/w/out")),
        "--export-3mf", "result.gcode.3mf",
        str(Path("/w/input.3mf")),
    ]


def test_build_args_without_profiles_uses_file_settings(tmp_path):
    req = SliceRequest(input_path=Path("in.3mf"), out_dir=Path("out"), plate=2)
    args = build_args(cfg(tmp_path, slicer_command=["orca"]), req)
    assert "--load-settings" not in args and "--load-filaments" not in args
    assert args[1:3] == ["--slice", "2"]


def test_build_args_needs_machine_and_process_together(tmp_path):
    req = SliceRequest(input_path=Path("in.3mf"), out_dir=Path("out"), machine=Path("m.json"))
    assert ["--load-settings", "m.json"] == build_args(cfg(tmp_path, slicer_command=["o"]), req)[3:5]


def test_run_slicer_returns_result_file(tmp_path):
    out = run_slicer(cfg(tmp_path), request(tmp_path))
    assert out.path.name == "result.gcode.3mf"
    assert zipfile.is_zipfile(out.path)
    assert "export 3mf done" in out.log_tail


def test_run_slicer_error_exit(tmp_path):
    with pytest.raises(SliceError, match="код 1") as e:
        run_slicer(cfg(tmp_path), request(tmp_path, b"FAIL"))
    assert "Nothing to be sliced" in e.value.log_tail


def test_run_slicer_no_output_file(tmp_path):
    with pytest.raises(SliceError, match="не создал"):
        run_slicer(cfg(tmp_path), request(tmp_path, b"NOOUT"))


def test_timeout(tmp_path):
    with pytest.raises(SliceError, match="не уложилась"):
        run_slicer(cfg(tmp_path, slice_timeout_seconds=1), request(tmp_path, b"HANG"))


def test_missing_slicer_binary(tmp_path):
    with pytest.raises(SliceError, match="не найден"):
        run_slicer(cfg(tmp_path, slicer_command=[str(tmp_path / "no-such-orca")]), request(tmp_path))


def test_log_tail_hides_paths_and_limits_size(tmp_path):
    text = "x" * 10000 + "\nfile /var/lib/qabatix-slicer/work/job-1/input.3mf\n/home/user/.config/OrcaSlicer ok\n"
    tail = log_tail(text, {"/var/lib/qabatix-slicer/work/job-1": "<задание>"})
    assert len(tail.encode("utf-8")) <= 4096
    assert "/var/lib" not in tail and "<задание>/input.3mf" in tail
    assert "/home/user" not in tail and "~/.config/OrcaSlicer ok" in tail



def test_detect_version_from_help(tmp_path):
    assert detect_version(cfg(tmp_path)) == "OrcaSlicer 2.3.1"


def test_detect_version_from_config(tmp_path):
    assert detect_version(cfg(tmp_path, slicer_version="2.5.3")) == "OrcaSlicer 2.5.3"


def test_detect_version_unknown(tmp_path):
    assert detect_version(cfg(tmp_path, slicer_command=[str(tmp_path / "nope")])) == "неизвестно"


def test_build_args_stl_arranges_on_bed(tmp_path):
    req = SliceRequest(input_path=Path("/w/input.stl"), out_dir=Path("/w/out"))
    args = build_args(cfg(tmp_path, slicer_command=["orca"]), req)
    assert args[-1] == str(Path("/w/input.stl"))
    assert args[args.index("--arrange") + 1] == "1"
    assert "--ensure-on-bed" in args


def test_build_args_3mf_keeps_layout(tmp_path):
    req = SliceRequest(input_path=Path("/w/input.3mf"), out_dir=Path("/w/out"))
    args = build_args(cfg(tmp_path, slicer_command=["orca"]), req)
    assert "--arrange" not in args and "--ensure-on-bed" not in args


def test_build_args_skip_objects(tmp_path):
    req = SliceRequest(input_path=Path("/w/input.3mf"), out_dir=Path("/w/out"), plate=1, skip_objects=(176, 199))
    args = build_args(cfg(tmp_path, slicer_command=["orca"]), req)
    assert args[args.index("--skip-objects") + 1] == "176,199"
    assert args[args.index("--slice") + 1] == "1"


def test_run_inspect_sizes(tmp_path):
    src = tmp_path / "input.3mf"
    src.write_bytes(b"PK model")
    assert run_inspect(cfg(tmp_path), src) == [
        {"name": "Кубик", "size_mm": [20.0, 20.0, 12.5], "copies": 2},
        {"name": "Шар", "size_mm": [15.1, 15.0, 15.0], "copies": 1},
    ]


def test_run_inspect_failure(tmp_path):
    src = tmp_path / "input.3mf"
    src.write_bytes(b"FAIL")
    with pytest.raises(SliceError, match="Просмотр файла"):
        run_inspect(cfg(tmp_path), src)


def test_parse_progress():
    line = b'{"message":"Generating G-code","plate_count":2,"plate_index":1,"plate_percent":80,"total_percent":39}'
    assert parse_progress(line) == 39
    assert parse_progress(b'{"total_percent":140}') == 100
    assert parse_progress(b'{"warning":"x"}') is None
    assert parse_progress(b"[]") is None and parse_progress(b"not json") is None


def test_pipe_argument_before_input(tmp_path):
    args = build_args(cfg(tmp_path, slicer_command=["orca"]), request(tmp_path), Path("/w/progress.pipe"))
    assert args[args.index("--pipe") + 1] == str(Path("/w/progress.pipe"))
    assert args[-1].endswith("input.3mf")


def test_progress_pipe_optional(tmp_path):
    with progress_pipe(tmp_path / "p", None) as pipe:
        assert pipe is None


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="именованные каналы есть только в Linux")
def test_progress_pipe_reads_lines(tmp_path):
    seen = []
    with progress_pipe(tmp_path / "p", seen.append) as pipe:
        fd = os.open(pipe, os.O_WRONLY | os.O_NONBLOCK)
        os.write(fd, b'{"total_percent":4}\n{"total_')
        os.write(fd, b'percent":51}\n')
        os.close(fd)
    assert seen == [4, 51]
    assert not (tmp_path / "p").exists()


def test_slicer_env_home(tmp_path):
    from dataclasses import replace

    from qabatix_slicer.config import Config
    from qabatix_slicer.slicer import slicer_env
    cfg = Config(api_key_sha256="0" * 64)
    assert slicer_env(cfg) is None
    env = slicer_env(replace(cfg, slicer_home=tmp_path / "w1"))
    assert env["HOME"] == str(tmp_path / "w1")
    assert (tmp_path / "w1").is_dir()


# --- 0.5.1: причина ошибки отдельными полями ---

def failure_of(tmp_path, content: str, **kw) -> dict:
    with pytest.raises(SliceError) as e:
        run_slicer(cfg(tmp_path, **kw), request(tmp_path, content.encode("utf-8")))
    return e.value.failure


def test_failure_from_result_json(tmp_path):
    report = '{"plate_index": 1, "return_code": -51, "error_string": "Some objects are outside"}'
    assert failure_of(tmp_path, "EXIT 205\n" + report) == {
        "exit_code": 205, "slicer_code": -51, "signal": None, "reason": "Some objects are outside", "plate": 1}


def test_failure_plate_zero_means_unknown(tmp_path):
    report = '{"plate_index": 0, "return_code": -51, "error_string": "x"}'
    assert failure_of(tmp_path, "EXIT 205\n" + report)["plate"] is None


@pytest.mark.parametrize("report", ["", "{broken", "[1, 2]", "null", '{"return_code": "x", "plate_index": true, "error_string": 5}'])
def test_failure_without_usable_result_json(tmp_path, report):
    assert failure_of(tmp_path, "EXIT 205\n" + report) == {
        "exit_code": 205, "slicer_code": -51, "signal": None, "reason": "", "plate": None}


@pytest.mark.parametrize("code, slicer_code, sig", [
    (205, -51, None), (154, -102, None), (255, -1, None), (139, None, 11), (137, None, 9),
    (-11, None, 11), (-9, None, 9), (1, None, None), (128, None, None)])
def test_failure_codes(tmp_path, code, slicer_code, sig):
    from qabatix_slicer.slicer import read_failure
    got = read_failure(tmp_path, code)
    assert (got["exit_code"], got["slicer_code"], got["signal"]) == (code, slicer_code, sig)


def test_failure_reason_hides_paths_and_is_short(tmp_path):
    text = "bad {input} /home/user/.config/x " + "я" * 1000
    reason = failure_of(tmp_path, 'EXIT 205\n{"return_code": -51, "error_string": "%s"}' % text, work_dir=tmp_path.parent)["reason"]
    assert reason.startswith(f"bad <задание>{os.sep}input.3mf ~/.config/x")
    assert tmp_path.as_posix() not in reason and str(tmp_path) not in reason and "/home/user" not in reason
    assert len(reason) == 500
