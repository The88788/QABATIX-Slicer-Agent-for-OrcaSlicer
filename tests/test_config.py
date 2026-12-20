import hashlib
from pathlib import Path

import pytest

from qabatix_slicer.config import ConfigError, load_config

HASH = hashlib.sha256(b"qsl_" + b"a" * 64).hexdigest()


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_minimal_config_gets_defaults(tmp_path):
    cfg = load_config(write(tmp_path, f'api_key_sha256 = "{HASH}"\n'))
    assert cfg.api_key_sha256 == HASH
    assert cfg.listen_host == "0.0.0.0"
    assert cfg.listen_port == 8080
    assert cfg.slicer_command == ["xvfb-run", "-a", "/opt/orcaslicer/AppRun"]
    assert cfg.system_profiles_dir == Path("/opt/orcaslicer-profiles")
    assert cfg.work_dir == Path("/var/lib/qabatix-slicer/work")
    assert cfg.slice_timeout_seconds == 900
    assert cfg.max_input_mb == 200
    assert cfg.max_queue == 200
    assert cfg.result_ttl_hours == 24


def test_full_config_is_read(tmp_path):
    cfg = load_config(write(tmp_path, f'''
api_key_sha256 = "{HASH.upper()}"
listen_host = "127.0.0.1"
listen_port = 9000
slicer_command = ["orca"]
system_profiles_dir = "/p"
work_dir = "/w"
slice_timeout_seconds = 60
max_input_mb = 5
max_queue = 3
result_ttl_hours = 2
extra_args = ["--arrange", "1"]
slicer_version = "2.5.3"
'''))
    assert cfg.api_key_sha256 == HASH
    assert cfg.listen_port == 9000
    assert cfg.slicer_command == ["orca"]
    assert cfg.work_dir == Path("/w")
    assert cfg.max_queue == 3
    assert cfg.extra_args == ["--arrange", "1"]
    assert cfg.slicer_version == "2.5.3"
    assert cfg.max_input_bytes == 5 * 1024 * 1024


def test_missing_key_hash_is_error(tmp_path):
    with pytest.raises(ConfigError, match="api_key_sha256"):
        load_config(write(tmp_path, "listen_port = 8080\n"))


def test_key_hash_must_be_sha256_hex(tmp_path):
    with pytest.raises(ConfigError, match="api_key_sha256"):
        load_config(write(tmp_path, 'api_key_sha256 = "qsl_plain_key"\n'))


def test_bad_number_is_error(tmp_path):
    with pytest.raises(ConfigError, match="max_queue"):
        load_config(write(tmp_path, f'api_key_sha256 = "{HASH}"\nmax_queue = 0\n'))


def test_bad_toml_is_config_error(tmp_path):
    with pytest.raises(ConfigError):
        load_config(write(tmp_path, "api_key_sha256 = \n"))


def test_missing_file_is_config_error(tmp_path):
    with pytest.raises(ConfigError, match="не найден"):
        load_config(tmp_path / "nope.toml")


def test_workers_default_and_value(tmp_path):
    assert load_config(write(tmp_path, f'api_key_sha256 = "{HASH}"\n')).workers == 1
    assert load_config(write(tmp_path, f'api_key_sha256 = "{HASH}"\nworkers = 3\n')).workers == 3


def test_workers_must_be_positive(tmp_path):
    with pytest.raises(ConfigError, match="workers"):
        load_config(write(tmp_path, f'api_key_sha256 = "{HASH}"\nworkers = 0\n'))


def test_load_settings_defaults(tmp_path):
    cfg = load_config(write(tmp_path, f'api_key_sha256 = "{HASH}"\n'))
    assert cfg.max_queue == 200
    assert cfg.auto_workers is False and cfg.inspect_lane is True
    assert cfg.cpu_limit_percent == 80 and cfg.min_free_memory_mb == 2048


def test_load_settings_values(tmp_path):
    text = f'api_key_sha256 = "{HASH}"\nauto_workers = true\ninspect_lane = false\ncpu_limit_percent = 90\nmin_free_memory_mb = 3000\n'
    cfg = load_config(write(tmp_path, text))
    assert cfg.auto_workers is True and cfg.inspect_lane is False
    assert cfg.cpu_limit_percent == 90 and cfg.min_free_memory_mb == 3000


@pytest.mark.parametrize("line,name", [("auto_workers = 1", "auto_workers"), ("cpu_limit_percent = 101", "cpu_limit_percent"),
                                       ("cpu_limit_percent = 0", "cpu_limit_percent")])
def test_load_settings_invalid(tmp_path, line, name):
    with pytest.raises(ConfigError, match=name):
        load_config(write(tmp_path, f'api_key_sha256 = "{HASH}"\n{line}\n'))
