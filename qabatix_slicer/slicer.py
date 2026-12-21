"""Запуск OrcaSlicer CLI и краткая сводка по нарезанному файлу.

Флаги CLI взяты по документации OrcaSlicer и должны быть сверены с `--help` установленной версии
(см. README, раздел «Что проверить на сервере»).
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator

from .config import Config
from .errors import SliceError

RESULT_NAME = "result.gcode.3mf"
LOG_TAIL_BYTES = 4096
REASON_CHARS = 500


@dataclass(frozen=True)
class SliceRequest:
    input_path: Path
    out_dir: Path
    machine: Path | None = None
    process: Path | None = None
    filaments: list[Path] = field(default_factory=list)
    plate: int = 0  # 0 — все столы
    skip_objects: tuple[int, ...] = ()  # identify_id моделей, которые не печатать
    progress: Callable[[int], None] | None = field(default=None, compare=False)  # ход нарезки, 0–100


@dataclass(frozen=True)
class SliceOutput:
    path: Path
    log_tail: str


def build_args(cfg: Config, req: SliceRequest, pipe: Path | None = None) -> list[str]:
    args = list(cfg.slicer_command) + ["--slice", str(req.plate)]
    settings = [str(p) for p in (req.machine, req.process) if p is not None]
    if settings:
        args += ["--load-settings", ";".join(settings)]
    if req.filaments:
        args += ["--load-filaments", ";".join(str(p) for p in req.filaments)]
    args += list(cfg.extra_args)
    if req.input_path.suffix.lower() == ".stl":
        # У STL нет расположения на столе: слайсер расставляет модель сам и ставит её на стол.
        args += ["--arrange", "1", "--ensure-on-bed"]
    if req.skip_objects:
        args += ["--skip-objects", ",".join(str(i) for i in req.skip_objects)]
    # Точный расход по слотам и моделям: Metadata/plate_N.statistics.json внутри результата.
    args += ["--export-statistics"]
    if pipe is not None:
        args += ["--pipe", str(pipe)]
    args += ["--allow-newer-file", "--outputdir", str(req.out_dir), "--export-3mf", RESULT_NAME, str(req.input_path)]
    return args


_HOME_RE = re.compile(r"(?:/home/[^/\s]+|/root)(?=/|\s|$)")


def hide_paths(text: str, replace: dict[str, str] | None = None) -> str:
    for old, new in (replace or {}).items():
        if old:
            text = text.replace(old, new)
    return _HOME_RE.sub("~", text)


def log_tail(text: str, replace: dict[str, str] | None = None) -> str:
    data = hide_paths(text, replace).encode("utf-8")[-LOG_TAIL_BYTES:]
    return data.decode("utf-8", errors="ignore")


def _whole(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def read_failure(out_dir: Path, code: int, hide: dict[str, str] | None = None) -> dict:
    """Причина ошибки отдельными полями: код завершения и result.json, который OrcaSlicer пишет на Linux.

    После аварийного закрытия файла нет, он может быть и повреждён: тогда остаётся только код завершения.
    """
    try:
        data = json.loads((out_dir / "result.json").read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        data = {}
    slicer_code = _whole(data.get("return_code"))
    sig = None
    if code < 0:
        sig = -code
    elif 128 < code < 154 and slicer_code is None:
        sig = code - 128  # xvfb-run передаёт гибель слайсера от сигнала N как 128+N
    if slicer_code is None and 154 <= code <= 255:
        slicer_code = code - 256  # свои отрицательные коды OrcaSlicer видны как 256-N
    reason = data.get("error_string")
    plate = _whole(data.get("plate_index"))
    return {
        "exit_code": code,
        "slicer_code": slicer_code,
        "signal": sig,
        "reason": hide_paths(reason, hide).strip()[:REASON_CHARS] if isinstance(reason, str) else "",
        "plate": plate if plate and plate > 0 else None,  # 0 — слайсер не указал стол
    }


def _kill(proc: subprocess.Popen) -> None:
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)  # xvfb-run запускает слайсер дочерним процессом
        else:
            proc.kill()
    except (ProcessLookupError, PermissionError, OSError):
        pass


def slicer_env(cfg: Config) -> dict[str, str] | None:
    """Окружение слайсера. Параллельные потоки получают свою домашнюю папку: OrcaSlicer пишет туда настройки."""
    if cfg.slicer_home is None:
        return None
    cfg.slicer_home.mkdir(parents=True, exist_ok=True)
    return {**os.environ, "HOME": str(cfg.slicer_home)}


def _execute(cfg: Config, args: list[str], cwd: Path, hide: dict[str, str], what: str,
             split: bool = False) -> tuple[int, str, str]:
    """Запуск слайсера без shell с таймаутом: (код, stdout, stderr). Без split stderr идёт в stdout."""
    try:
        proc = subprocess.Popen(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE if split else subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            cwd=str(cwd),
            env=slicer_env(cfg),
            start_new_session=(os.name == "posix"),
        )
    except FileNotFoundError:
        raise SliceError("Слайсер не найден на сервере агента. Проверьте slicer_command в настройках.") from None
    try:
        output, errors = proc.communicate(timeout=cfg.slice_timeout_seconds)
    except subprocess.TimeoutExpired:
        _kill(proc)
        output, errors = proc.communicate()
        minutes = max(1, round(cfg.slice_timeout_seconds / 60))
        raise SliceError(
            f"{what} не уложил{'ась' if what == 'Нарезка' else 'ся'} в {minutes} мин и остановлен{'а' if what == 'Нарезка' else ''}.",
            log_tail((output + (errors or b"")).decode("utf-8", errors="replace"), hide),
        ) from None
    return proc.returncode, output.decode("utf-8", errors="replace"), (errors or b"").decode("utf-8", errors="replace")


def parse_progress(line: bytes) -> int | None:
    """Процент из строки канала --pipe: {"plate_index", "plate_count", "plate_percent", "total_percent", "message"|"warning"}."""
    try:
        value = json.loads(line.decode("utf-8", errors="replace")).get("total_percent")
    except (ValueError, AttributeError):
        return None
    return max(0, min(100, value)) if isinstance(value, int) and not isinstance(value, bool) else None


@contextmanager
def progress_pipe(path: Path, report: Callable[[int], None] | None) -> Iterator[Path | None]:
    """Именованный канал, в который слайсер пишет ход нарезки. Не вышло создать — нарезка идёт без процента.

    Читатель открыт до завершения слайсера: запись в закрытый канал оборвала бы его сигналом SIGPIPE.
    """
    if report is None or not hasattr(os, "mkfifo"):
        yield None
        return
    try:
        path.unlink(missing_ok=True)
        os.mkfifo(path, 0o600)
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        path.unlink(missing_ok=True)
        yield None
        return
    stop = threading.Event()

    def read() -> None:
        rest = b""
        while True:
            last = stop.is_set()
            try:
                chunk = os.read(fd, 65536)
            except BlockingIOError:
                chunk = b""
            except OSError:
                return
            if chunk:
                *lines, rest = (rest + chunk).split(b"\n")
                rest = rest[-65536:]
                for line in lines:
                    percent = parse_progress(line)
                    if percent is not None:
                        report(percent)
            elif last:
                return
            else:
                stop.wait(0.3)

    reader = threading.Thread(target=read, name="slicer-progress", daemon=True)
    reader.start()
    try:
        yield path
    finally:
        stop.set()
        reader.join(timeout=5)
        os.close(fd)
        path.unlink(missing_ok=True)


def run_slicer(cfg: Config, req: SliceRequest) -> SliceOutput:
    hide = {str(req.out_dir.parent): "<задание>", str(cfg.work_dir): "<рабочий каталог>"}
    with progress_pipe(req.out_dir.parent / "progress.pipe", req.progress) as pipe:
        code, text, _ = _execute(cfg, build_args(cfg, req, pipe), req.out_dir, hide, "Нарезка")
    tail = log_tail(text, hide)
    if code != 0:
        raise SliceError(f"Слайсер завершился с ошибкой (код {code}).", tail, code=code,
                         failure=read_failure(req.out_dir, code, hide))
    result = req.out_dir / RESULT_NAME
    if not result.is_file():
        found = sorted(req.out_dir.glob("*.3mf"))
        if not found:
            raise SliceError("Слайсер не создал нарезанный файл.", tail)
        result = found[0]
    return SliceOutput(path=result, log_tail=tail)



def run_inspect(cfg: Config, input_path: Path) -> list[dict]:
    """Размеры моделей без нарезки (OrcaSlicer --inspect-mesh): [{name, size_mm, copies}] в порядке файла."""
    hide = {str(input_path.parent): "<задание>", str(cfg.work_dir): "<рабочий каталог>"}
    args = list(cfg.slicer_command) + ["--inspect-mesh", "--allow-newer-file", str(input_path)]
    code, out, err = _execute(cfg, args, input_path.parent, hide, "Просмотр файла", split=True)
    if code != 0:
        raise SliceError(f"Просмотр файла не удался: слайсер завершился с ошибкой (код {code}).", log_tail(out + err, hide))
    start = out.find("{") if out.lstrip().startswith("{") else out.find("\n{")
    try:
        data = json.loads(out[start:]) if start >= 0 else None
    except json.JSONDecodeError:
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("objects"), list):
        raise SliceError("Просмотр файла не удался: слайсер не вернул список моделей.", log_tail(out + err, hide))
    result = []
    for o in data["objects"]:
        size = ((o.get("bbox_world") or {}).get("size") or [None, None, None])[:3]
        result.append({
            "name": str(o.get("name") or ""),
            "size_mm": [round(float(v), 1) if isinstance(v, (int, float)) else None for v in size],
            "copies": int(o.get("instance_count") or 1),
        })
    return result


_VERSION_RE = re.compile(r"OrcaSlicer[-_ ]?v?(\d+(?:\.\d+)+)", re.I)


def detect_version(cfg: Config) -> str:
    if cfg.slicer_version:
        return f"OrcaSlicer {cfg.slicer_version}"
    try:
        done = subprocess.run(list(cfg.slicer_command) + ["--help"], capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return "неизвестно"
    m = _VERSION_RE.search((done.stdout + done.stderr).decode("utf-8", errors="replace"))
    return f"OrcaSlicer {m.group(1)}" if m else "неизвестно"
