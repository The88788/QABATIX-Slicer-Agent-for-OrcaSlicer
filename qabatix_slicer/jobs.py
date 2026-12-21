"""Очередь заданий на диске: <work_dir>/jobs/<id>/{job.json, input.3mf|input.stl, profiles/, out/}.

Виды заданий: slice — нарезка; inspect — столы и модели файла без нарезки.

Перезапуск не теряет заданий: начатое задание снова ставится в очередь. Готовые и упавшие задания
удаляются через result_ttl_hours после завершения.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import threading
import time
import uuid
import zipfile
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import BinaryIO, Callable

from .analysis import AnalysisError, analyze
from .config import Config
from .errors import JobError, QueueFull, SliceError, TooLarge
from .formats import HEAD_BYTES, detect
from .load import SystemLoad
from .model3mf import clean_project_settings, color_count, describe, drop_project_settings, keep_build_items, select
from .png import PngError, object_centers
from .profiles import ProfileLibrary
from .slicer import SliceOutput, SliceRequest, run_inspect, run_slicer

log = logging.getLogger("qabatix_slicer")

_ID = re.compile(r"^[0-9a-f]{32}$")
_ACTIVE = ("queued", "slicing")
_KILLED = (-9, 137)  # слайсер убит сигналом KILL: обычно нехватка памяти
_CHUNK = 1024 * 1024


@dataclass(frozen=True)
class JobParams:
    machine: str
    process: str
    filaments: list[str]
    plate: int = 0
    overrides: dict[str, str] = field(default_factory=dict)
    objects: list[int] = field(default_factory=list)  # номера моделей для нарезки; пусто — все


class JobStore:
    def __init__(
        self,
        cfg: Config,
        profiles: ProfileLibrary,
        slice_fn: Callable[[Config, SliceRequest], SliceOutput] = run_slicer,
        clock: Callable[[], float] = time.time,
        inspect_fn: Callable[[Config, Path], list[dict]] = run_inspect,
    ) -> None:
        self.cfg = cfg
        self.profiles = profiles
        self.slice_fn = slice_fn
        self.inspect_fn = inspect_fn
        self.clock = clock
        self.root = cfg.work_dir / "jobs"
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.wake = Wake()
        self.records: dict[str, dict] = {}
        self.stages: dict[str, str] = {}  # этап заданий в работе: slice, analyze, inspect
        self.progress: dict[str, int] = {}  # процент нарезки; нет записи — слайсер его ещё не сообщал
        self.load_fn: Callable[[], tuple[float | None, int | None]] = SystemLoad()
        self.ramp_seconds = 4.0  # auto_workers: пауза после начала задания, пока оно не загрузит процессор
        self.by_key: dict[str, str] = {}
        self._load()


    # --- хранение ---

    def _load(self) -> None:
        for folder in sorted(self.root.iterdir()):
            if not folder.is_dir():
                continue
            try:
                rec = json.loads((folder / "job.json").read_text(encoding="utf-8"))
                if not isinstance(rec, dict) or rec.get("job_id") != folder.name:
                    raise ValueError
            except (OSError, ValueError):
                log.warning("Повреждённое задание удалено: %s", folder.name)
                shutil.rmtree(folder, ignore_errors=True)
                continue
            if rec["status"] == "slicing":
                rec["status"] = "queued"
                self._save(rec)
            self.records[rec["job_id"]] = rec
            if rec.get("key"):
                self.by_key[rec["key"]] = rec["job_id"]

    def _save(self, rec: dict) -> None:
        folder = self.root / rec["job_id"]
        tmp = folder / "job.json.tmp"
        tmp.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, folder / "job.json")

    @staticmethod
    def public(rec: dict) -> dict:
        out = {k: rec[k] for k in ("job_id", "kind", "status", "format", "created_at", "started_at", "finished_at") if k in rec}
        for k in ("error", "log_tail", "failure", "result"):
            if rec.get(k) is not None:
                out[k] = rec[k]
        return out

    # --- API ---

    def create(self, params: JobParams | None, body: BinaryIO, length: int, sha256: str | None = None,
               idempotency_key: str | None = None, kind: str = "slice") -> dict:
        key = (idempotency_key or "").strip()[:100] or None
        with self.lock:
            if key and key in self.by_key and self.by_key[key] in self.records:
                return self.public(self.records[self.by_key[key]])
            if sum(1 for r in self.records.values() if r["status"] in _ACTIVE) >= self.cfg.max_queue:
                raise QueueFull(f"Очередь нарезки заполнена ({self.cfg.max_queue} заданий). Повторите позже.")
        if length > self.cfg.max_input_bytes:
            raise TooLarge(f"Файл больше {self.cfg.max_input_mb} МБ (max_input_mb).")
        job_id = uuid.uuid4().hex
        folder = self.root / job_id
        folder.mkdir()
        try:
            if kind == "slice":
                self.profiles.write_job_profiles(folder / "profiles", params.machine, params.process,
                                                 list(params.filaments), dict(params.overrides))
            digest = self._receive(body, length, folder / "input.bin")
            if sha256 and digest != sha256.strip().lower():
                raise JobError("Контрольная сумма файла не совпала: файл повреждён при передаче.")
            with open(folder / "input.bin", "rb") as fh:
                fmt = detect(fh.read(HEAD_BYTES), length)
            if fmt is None:
                raise JobError("Файл не является 3MF или STL.")
            if kind == "slice" and fmt == "stl" and len(params.filaments) != 1:
                raise JobError("У STL нет цветов: укажите один пластик (filament).")
            source = folder / f"input.{fmt}"
            os.replace(folder / "input.bin", source)
            if fmt == "3mf":
                clean_project_settings(source)
                if kind == "slice":
                    self._check_filaments(source, len(params.filaments))
            rec = {"job_id": job_id, "key": key, "kind": kind, "status": "queued", "created_at": self.clock(),
                   "params": asdict(params) if params else {}, "size": length, "format": fmt}
            if kind == "slice" and params.objects:
                rec["select"] = self._select(source, fmt, params)
            with self.lock:
                if key and key in self.by_key and self.by_key[key] in self.records:  # гонка двух одинаковых запросов
                    shutil.rmtree(folder, ignore_errors=True)
                    return self.public(self.records[self.by_key[key]])
                self._save(rec)
                self.records[job_id] = rec
                if key:
                    self.by_key[key] = job_id
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        log.info("Задание %s принято (%d КБ, %s).", job_id, length // 1024, params.machine if params else "просмотр")
        self.wake.set()
        return self.public(rec)

    @staticmethod
    def _check_filaments(source: Path, given: int) -> None:
        """Лишние профили пластика роняют OrcaSlicer (Segmentation fault). Недостающие он дополняет сам."""
        colors = color_count(source)
        if colors is None or given <= colors:
            return
        word = "цветов"
        if colors % 100 not in (11, 12, 13, 14):
            word = {1: "цвет", 2: "цвета", 3: "цвета", 4: "цвета"}.get(colors % 10, word)
        raise JobError(f"В файле {colors} {word}, а профилей пластика {given}.")

    @staticmethod
    def _select(source: Path, fmt: str, params: JobParams) -> dict:
        """Проверить выбор моделей; у простого 3MF невыбранные модели убираются из файла сразу."""
        described = describe(source, fmt)
        sel = select(described, [int(i) for i in params.objects])
        if params.plate and params.plate != sel["plate"]:
            raise JobError(f"Выбранные модели не на столе {params.plate}, а на столе {sel['plate']}.")
        skip = sel["skip"]
        if described["kind"] == "plain":
            tmp = source.with_suffix(".sel.3mf")
            keep_build_items(source, tmp, sel["keep"])
            os.replace(tmp, source)
            skip = []
        elif described["kind"] == "stl":
            skip = []
        return {"plate": sel["plate"], "keep": sel["keep"], "skip": skip}

    def _receive(self, body: BinaryIO, length: int, dest: Path) -> str:
        digest = hashlib.sha256()
        left = length
        with open(dest, "wb") as out:
            while left > 0:
                chunk = body.read(min(_CHUNK, left))
                if not chunk:
                    raise JobError("Файл передан не полностью.")
                left -= len(chunk)
                digest.update(chunk)
                out.write(chunk)
        return digest.hexdigest()

    def get(self, job_id: str) -> dict | None:
        if not isinstance(job_id, str) or not _ID.match(job_id):
            return None
        with self.lock:
            rec = self.records.get(job_id)
            if rec is None:
                return None
            out = self.public(rec)
            if rec["status"] == "queued":  # сколько заданий впереди в той же очереди, с теми, что режутся сейчас
                lane = self._lane(rec)
                out["ahead"] = sum(1 for r in self.records.values() if self._lane(r) == lane and (
                    r["status"] == "slicing" or (r["status"] == "queued" and r["created_at"] < rec["created_at"])))
            elif rec["status"] == "slicing":
                stage = self.stages.get(job_id, "slice")
                out["stage"] = stage
                if stage == "slice" and job_id in self.progress:
                    out["progress"] = self.progress[job_id]
            return out

    def list_ids(self) -> list[str]:
        with self.lock:
            return list(self.records)

    def queue_size(self) -> int:
        with self.lock:
            return sum(1 for r in self.records.values() if r["status"] in _ACTIVE)

    def result_path(self, job_id: str) -> Path | None:
        rec = self.get(job_id)
        if not rec or rec["status"] != "done":
            return None
        path = self.root / job_id / "out" / "result.gcode.3mf"
        return path if path.is_file() else None

    def preview(self, job_id: str, plate: int, which: str) -> bytes | None:
        """Картинка стола готового задания: which = plate (общий вид) или top (вид сверху)."""
        rec = self.get(job_id)
        if not rec or rec["status"] != "done":
            return None
        folder = self.root / job_id
        source = folder / "out" / "result.gcode.3mf"
        if not source.is_file():
            source = folder / "input.3mf"
        name = f"Metadata/{'top' if which == 'top' else 'plate'}_{int(plate)}.png"
        try:
            with zipfile.ZipFile(source) as z:
                return z.read(name) if name in z.namelist() else None
        except (OSError, zipfile.BadZipFile):
            return None

    def delete(self, job_id: str) -> bool:
        """False — задания нет; JobError — задание сейчас режется."""
        if not isinstance(job_id, str) or not _ID.match(job_id):
            return False
        with self.lock:
            rec = self.records.get(job_id)
            if rec is None:
                return False
            if rec["status"] == "slicing":
                raise JobError("Задание сейчас режется, удалить его нельзя.")
            del self.records[job_id]
            if rec.get("key"):
                self.by_key.pop(rec["key"], None)
        shutil.rmtree(self.root / job_id, ignore_errors=True)
        return True

    def cleanup(self) -> None:
        limit = self.cfg.result_ttl_hours * 3600
        now = self.clock()
        with self.lock:
            old = [r["job_id"] for r in self.records.values()
                   if r["status"] not in _ACTIVE and now - (r.get("finished_at") or now) > limit]
        for job_id in old:
            self.delete(job_id)
            log.info("Задание %s удалено по сроку хранения.", job_id)

    # --- выполнение ---

    def _lane(self, rec: dict) -> str:
        """Очередь задания: просмотры идут своей очередью, если включён inspect_lane."""
        return "inspect" if self.cfg.inspect_lane and rec.get("kind") == "inspect" else "slice"

    def _claim(self, lane: str | None = None, check: Callable[[dict], bool] | None = None) -> dict | None:
        """Отметить самое старое задание очереди как «режется» (вызывать под self.lock)."""
        queued = sorted((r for r in self.records.values() if r["status"] == "queued"
                         and (lane is None or self._lane(r) == lane)), key=lambda r: r["created_at"])
        if not queued or (check is not None and not check(queued[0])):
            return None
        rec = queued[0]
        rec["status"] = "slicing"
        rec["started_at"] = self.clock()
        self.stages[rec["job_id"]] = "inspect" if rec.get("kind") == "inspect" else "slice"
        self.progress.pop(rec["job_id"], None)
        self._save(rec)
        return rec

    def run_next(self, cfg: Config | None = None, lane: str | None = None) -> bool:
        """Взять из очереди самое старое задание и выполнить его. cfg — настройки потока (worker_config)."""
        with self.lock:
            rec = self._claim(lane)
        if rec is None:
            return False
        self._execute(rec, cfg)
        return True

    def _execute(self, rec: dict, cfg: Config | None) -> None:
        try:
            self._run(rec, cfg or self.cfg)
        finally:
            with self.lock:
                self.stages.pop(rec["job_id"], None)
                self.progress.pop(rec["job_id"], None)
            self.wake.set()  # место освободилось

    def _set_stage(self, job_id: str, stage: str) -> None:
        with self.lock:
            self.stages[job_id] = stage

    def _reporter(self, job_id: str) -> Callable[[int], None]:
        def report(percent: int) -> None:
            """Процент от слайсера; назад не идёт."""
            with self.lock:
                self.progress[job_id] = max(self.progress.get(job_id, 0), percent)
        return report

    def _sizes(self, source: Path, cfg: Config) -> tuple[dict[str, list], str | None]:
        """Размеры моделей по названию (OrcaSlicer --inspect-mesh); ошибка не мешает заданию."""
        temp = source.parent / "sizes"
        try:
            if source.suffix == ".3mf":  # копия без настроек печати; имя файла то же
                temp.mkdir(exist_ok=True)
                source = Path(shutil.copyfile(source, temp / source.name))
                drop_project_settings(source)
            found = self.inspect_fn(cfg, source)
        except (SliceError, OSError) as e:
            return {}, str(e) if isinstance(e, SliceError) else "Размеры моделей не определены: не хватило места или нет доступа к диску."
        finally:
            shutil.rmtree(temp, ignore_errors=True)
        sizes: dict[str, list] = {}
        for o in found:
            sizes.setdefault(o["name"], o["size_mm"])
        return sizes, None

    @staticmethod
    def _size_for(sizes: dict[str, list], name: str, names: list[str]):
        if name in sizes:
            return sizes[name]
        if len(sizes) == 1 and len(set(names)) == 1:  # одна модель (STL): имя у слайсера своё
            return next(iter(sizes.values()))
        return None

    @staticmethod
    def _input_ids(result: dict, source: Path, fmt: str, keep: list[int] | None) -> None:
        """Номера моделей в результате — как в просмотре файла. У проектного 3MF это identify_id и так;
        у простого 3MF слайсер даёт свои номера, поэтому модель находится по названию и копии."""
        objects = [o for p in result["plates"] for o in p.get("objects", []) if "copy" in o]  # только точные столы
        if fmt == "stl":
            for o in objects:
                o["id"] = 1
            return
        try:
            described = describe(source, fmt)
        except JobError:
            return
        if described["kind"] != "plain":
            return
        original = list(keep) if keep else [o["id"] for o in described["objects"]]
        by_key = {(o["name"], o["copy"]): original[n] for n, o in enumerate(described["objects"]) if n < len(original)}
        for o in objects:
            o["id"] = by_key.get((o["name"], o["copy"]))

    def _inspect(self, rec: dict, cfg: Config) -> dict:
        folder = self.root / rec["job_id"]
        fmt = rec.get("format", "3mf")
        source = folder / f"input.{fmt}"
        described = describe(source, fmt)
        sizes, warning = self._sizes(source, cfg)
        names = [o["name"] for o in described["objects"]]
        centers: dict[int, dict] = {}
        previews: set[int] = set()
        if fmt == "3mf":
            with zipfile.ZipFile(source) as z:
                entries = set(z.namelist())
                for p in described["plates"]:
                    if f"Metadata/plate_{p['index']}.png" in entries:
                        previews.add(p["index"])
                    pick = f"Metadata/pick_{p['index']}.png"
                    if pick in entries and described["kind"] == "project":
                        try:
                            centers[p["index"]] = object_centers(z.read(pick))
                        except PngError:
                            pass
        result = {
            "format": fmt,
            "kind": described["kind"],
            "plates": [{**p, "preview": p["index"] in previews} for p in described["plates"]],
            "objects": [{**o, "size_mm": self._size_for(sizes, o["name"], names),
                         "pos": centers.get(o["plate"], {}).get(o["id"])} for o in described["objects"]],
        }
        if warning:
            result["warning"] = warning
        return result

    def _run(self, rec: dict, cfg: Config) -> None:
        job_id = rec["job_id"]
        if rec.get("kind") == "inspect":
            log.info("Задание %s: просмотр файла.", job_id)
            try:
                update = {"status": "done", "result": self._inspect(rec, cfg)}
                log.info("Задание %s: готово.", job_id)
            except JobError as e:
                update = {"status": "failed", "error": str(e)}
            except Exception:  # noqa: BLE001
                log.exception("Задание %s: внутренняя ошибка агента.", job_id)
                update = {"status": "failed", "error": "Внутренняя ошибка агента нарезки. Подробности — в журнале агента."}
            with self.lock:
                if job_id in self.records:
                    rec.update(update)
                    rec["finished_at"] = self.clock()
                    self._save(rec)
            return
        folder = self.root / job_id
        params = rec["params"]
        profiles = folder / "profiles"
        out_dir = folder / "out"
        shutil.rmtree(out_dir, ignore_errors=True)
        out_dir.mkdir()
        filaments = sorted(profiles.glob("filament_*.json"), key=lambda p: int(p.stem.split("_")[1]))
        sel = rec.get("select") or {}
        source = folder / f"input.{rec.get('format', '3mf')}"
        req = SliceRequest(input_path=source, out_dir=out_dir, machine=profiles / "machine.json",
                           process=profiles / "process.json", filaments=filaments,
                           plate=int(sel.get("plate") or params.get("plate", 0)),
                           skip_objects=tuple(int(i) for i in sel.get("skip", [])), progress=self._reporter(job_id))
        log.info("Задание %s: нарезка.", job_id)
        update: dict = {}
        try:
            out = self.slice_fn(cfg, req)
            if out.path != out_dir / "result.gcode.3mf":
                os.replace(out.path, out_dir / "result.gcode.3mf")
            self._set_stage(job_id, "analyze")
            try:
                result = analyze(out_dir / "result.gcode.3mf")
            except AnalysisError as e:
                result = {"slicer": None, "seconds": None, "plates": [], "warning": str(e)}
            if any(p.get("objects") for p in result["plates"]):
                self._input_ids(result, source, rec.get("format", "3mf"), sel.get("keep"))
                sizes, warning = self._sizes(source, cfg)
                for p in result["plates"]:
                    names = [o["name"] for o in p["objects"]]
                    for o in p["objects"]:
                        o["size_mm"] = self._size_for(sizes, o["name"], names)
                if warning:
                    result["size_warning"] = warning
            update = {"status": "done", "result": result, "log_tail": out.log_tail}
            log.info("Задание %s: готово.", job_id)
        except SliceError as e:
            if e.code in _KILLED and not rec.get("solo"):
                # слайсер убит (обычно нехватка памяти, когда режется несколько заданий): повторить одному
                with self.lock:
                    if job_id in self.records:
                        rec.update(status="queued", solo=True, attempts=rec.get("attempts", 0) + 1)
                        rec.pop("started_at", None)
                        self._save(rec)
                log.warning("Задание %s: слайсер остановлен (код %s), повтор без других заданий.", job_id, e.code)
                self.wake.set()
                return
            error = str(e)
            if e.code in _KILLED:
                error += " Слайсер остановлен системой, скорее всего не хватило памяти: увеличьте SLICER_MEM_LIMIT."
            update = {"status": "failed", "error": error, "log_tail": e.log_tail}
            if e.failure is not None:
                update["failure"] = e.failure
            log.warning("Задание %s: %s", job_id, error)
        except Exception:  # noqa: BLE001 — задание не должно остаться «режется» навсегда
            log.exception("Задание %s: внутренняя ошибка агента.", job_id)
            update = {"status": "failed", "error": "Внутренняя ошибка агента нарезки. Подробности — в журнале агента."}
        with self.lock:
            if job_id not in self.records:
                return
            rec.update(update)
            rec["finished_at"] = self.clock()
            self._save(rec)

    def run_forever(self, stop: threading.Event, cfg: Config | None = None, cleanup: bool = True,
                    lane: str | None = None) -> None:
        """Один поток: берёт задания по одному (поток просмотров и одиночный режим)."""
        last_cleanup = 0.0
        signal = self.wake.listener()
        while not stop.is_set():
            if cleanup and self.clock() - last_cleanup > 600:
                self.cleanup()
                last_cleanup = self.clock()
            if not self.run_next(cfg, lane):
                signal.wait(timeout=5)
                signal.clear()

    def dispatch(self, stop: threading.Event) -> None:
        """Очередь нарезки: начинает задания, пока есть место (workers) и, при auto_workers, свободные ресурсы."""
        lanes = self.cfg.workers + (1 if self.cfg.inspect_lane else 0)
        free = list(range(self.cfg.workers))
        running: dict[int, tuple[threading.Thread, dict]] = {}
        last_cleanup = 0.0
        ramp_until = 0.0
        signal = self.wake.listener()
        while True:
            for slot, (thread, _) in list(running.items()):
                if not thread.is_alive():
                    del running[slot]
                    free.append(slot)
            if stop.is_set():
                break
            if self.clock() - last_cleanup > 600:
                self.cleanup()
                last_cleanup = self.clock()
            started = None
            cpu, free_mb = self.load_fn() if self.cfg.auto_workers else (None, None)  # замер на каждом круге: окно ~2 с
            if free and (not running or time.monotonic() >= ramp_until):
                solo = any(r.get("solo") for _, r in running.values())
                with self.lock:
                    started = self._claim("slice", lambda r: can_start_job(
                        self.cfg, r, running=len(running), solo_running=solo, cpu=cpu, free_mb=free_mb))
            if started is not None:
                free.sort()
                slot = free.pop(0)
                cfg = worker_config(self.cfg, slot) if lanes > 1 else self.cfg
                thread = threading.Thread(target=self._execute, args=(started, cfg), name=f"slicer-{slot + 1}", daemon=True)
                running[slot] = (thread, started)
                thread.start()
                if self.cfg.auto_workers:
                    ramp_until = time.monotonic() + self.ramp_seconds  # дать новому заданию загрузить процессор
                continue
            signal.wait(timeout=min(2.0, max(0.05, ramp_until - time.monotonic())) if running else 5)
            signal.clear()
        for thread, _ in running.values():
            thread.join()

    def start(self, stop: threading.Event) -> list[threading.Thread]:
        """Запустить очередь нарезки и, если включён inspect_lane, отдельный поток просмотров."""
        shutil.rmtree(self.cfg.work_dir / "home", ignore_errors=True)
        threads = [threading.Thread(target=self.dispatch, args=(stop,), name="slicer-queue", daemon=True)]
        if self.cfg.inspect_lane:
            cfg = worker_config(self.cfg, self.cfg.workers)
            threads.append(threading.Thread(target=self.run_forever, args=(stop, cfg, False, "inspect"),
                                            name="slicer-inspect", daemon=True))
        for t in threads:
            t.start()
        return threads


class Wake:
    """Сигнал «есть работа»: будит все потоки агента (у каждого свой Event, чтобы один не съел сигнал другого)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._events: list[threading.Event] = []

    def listener(self) -> threading.Event:
        event = threading.Event()
        with self._lock:
            self._events.append(event)
        return event

    def set(self) -> None:
        with self._lock:
            events = list(self._events)
        for event in events:
            event.set()


def can_start(cfg: Config, running: int, cpu: float | None, free_mb: int | None) -> bool:
    """Можно ли начать ещё одно задание нарезки. Одно задание режется всегда; дальше — до потолка workers,
    а при auto_workers — только пока процессор занят меньше cpu_limit_percent и хватает памяти."""
    if running == 0:
        return True
    if running >= cfg.workers:
        return False
    if not cfg.auto_workers:
        return True
    if cpu is not None and cpu >= cfg.cpu_limit_percent:
        return False
    if free_mb is not None and free_mb < cfg.min_free_memory_mb:
        return False
    return True


def can_start_job(cfg: Config, rec: dict, running: int, solo_running: bool, cpu: float | None,
                  free_mb: int | None) -> bool:
    """can_start с учётом повтора: задание, которому не хватило памяти, режется одно."""
    if solo_running or (rec.get("solo") and running > 0):
        return False
    return can_start(cfg, running, cpu, free_mb)


def worker_config(cfg: Config, index: int) -> Config:
    """Настройки потока. Если слайсер может работать в нескольких экземплярах (workers > 1 или поток просмотров),
    у каждого потока свой виртуальный экран (xvfb-run -n вместо -a: одновременный запуск с -a может выбрать
    один экран) и своя домашняя папка в рабочем каталоге."""
    if cfg.workers + (1 if cfg.inspect_lane else 0) <= 1:
        return cfg
    command = list(cfg.slicer_command)
    if command and Path(command[0]).name == "xvfb-run" and "-a" in command:
        at = command.index("-a")
        command[at:at + 1] = ["-n", str(100 + index)]
    return replace(cfg, slicer_command=command, slicer_home=cfg.work_dir / "home" / str(index + 1))
