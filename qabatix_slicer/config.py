"""Чтение настроек агента из config.toml."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


class ConfigError(Exception):
    """Ошибка в файле настроек."""


@dataclass(frozen=True)
class Config:
    api_key_sha256: str = field(repr=False)
    listen_host: str = "0.0.0.0"
    listen_port: int = 8080
    slicer_command: list[str] = field(default_factory=lambda: ["xvfb-run", "-a", "/opt/orcaslicer/AppRun"])
    system_profiles_dir: Path = Path("/opt/orcaslicer-profiles")
    work_dir: Path = Path("/var/lib/qabatix-slicer/work")
    slice_timeout_seconds: int = 900
    max_input_mb: int = 200
    max_queue: int = 200
    result_ttl_hours: int = 24
    extra_args: list[str] = field(default_factory=list)
    slicer_version: str = ""
    workers: int = 1  # сколько заданий резать одновременно (при auto_workers — потолок)
    auto_workers: bool = False  # начинать следующее задание по нагрузке процессора и памяти
    cpu_limit_percent: int = 80  # auto_workers: не начинать новое задание, если процессор занят больше
    min_free_memory_mb: int = 2048  # auto_workers: не начинать новое задание, если свободной памяти меньше
    inspect_lane: bool = True  # просмотры файлов в своём потоке, не ждут нарезку
    slicer_home: Path | None = None  # своя домашняя папка слайсера у каждого потока (не из config.toml)

    @property
    def max_input_bytes(self) -> int:
        return self.max_input_mb * 1024 * 1024


_INTS = ("listen_port", "slice_timeout_seconds", "max_input_mb", "max_queue", "result_ttl_hours", "workers",
         "cpu_limit_percent", "min_free_memory_mb")
_BOOLS = ("auto_workers", "inspect_lane")
_PERCENTS = ("cpu_limit_percent",)
_STRS = ("listen_host", "slicer_version")
_LISTS = ("slicer_command", "extra_args")
_PATHS = ("system_profiles_dir", "work_dir")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def load_config(path: Path) -> Config:
    try:
        raw = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"Файл настроек не найден: {path}") from None
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise ConfigError(f"Файл настроек повреждён: {e}") from None

    key_hash = raw.get("api_key_sha256")
    key_hash = key_hash.strip().lower() if isinstance(key_hash, str) else ""
    if not _SHA256.match(key_hash):
        raise ConfigError("Не задан хэш ключа (api_key_sha256): 64 шестнадцатеричных символа. Получите его командой --new-key.")

    kwargs: dict = {"api_key_sha256": key_hash}
    for name in _INTS:
        if name in raw:
            value = raw[name]
            if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
                raise ConfigError(f"Параметр {name} должен быть целым числом больше нуля.")
            kwargs[name] = value
    for name in _PERCENTS:
        if name in kwargs and kwargs[name] > 100:
            raise ConfigError(f"Параметр {name} — процент от 1 до 100.")
    for name in _BOOLS:
        if name in raw:
            if not isinstance(raw[name], bool):
                raise ConfigError(f"Параметр {name} должен быть true или false.")
            kwargs[name] = raw[name]
    for name in _STRS:
        if name in raw:
            if not isinstance(raw[name], str):
                raise ConfigError(f"Параметр {name} должен быть строкой.")
            kwargs[name] = raw[name].strip()
    for name in _LISTS:
        if name in raw:
            value = raw[name]
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise ConfigError(f"Параметр {name} должен быть списком строк.")
            kwargs[name] = list(value)
    if "slicer_command" in kwargs and not kwargs["slicer_command"]:
        raise ConfigError("Параметр slicer_command не может быть пустым.")
    for name in _PATHS:
        if name in raw:
            if not isinstance(raw[name], str) or not raw[name].strip():
                raise ConfigError(f"Параметр {name} должен быть путём к каталогу.")
            kwargs[name] = Path(raw[name])
    return Config(**kwargs)
