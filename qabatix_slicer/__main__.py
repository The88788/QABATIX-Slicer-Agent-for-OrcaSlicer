"""Запуск: python -m qabatix_slicer [--config PATH] [--check | --profiles [ПРИНТЕР] | --slice-file 3MF|STL | --inspect-file 3MF|STL | --new-key]."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import secrets
import shutil
import signal
import sys
import tempfile
import threading
from dataclasses import replace
from pathlib import Path

from . import __version__
from .config import ConfigError, load_config
from .errors import JobError
from .jobs import JobParams, JobStore
from .profiles import ProfileLibrary
from .server import make_server
from .slicer import detect_version

DEFAULT_CONFIG = "/etc/qabatix-slicer/config.toml"
log = logging.getLogger("qabatix_slicer")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="qabatix-slicer", description="QABATIX Slicer Agent for OrcaSlicer")
    parser.add_argument("--config", default=DEFAULT_CONFIG, help=f"файл настроек (по умолчанию {DEFAULT_CONFIG})")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--new-key", action="store_true", help="выпустить ключ для CRM и строку для config.toml")
    mode.add_argument("--check", action="store_true", help="версия слайсера и число профилей")
    mode.add_argument("--profiles", nargs="?", const="", metavar="ПРИНТЕР", help="список принтеров или профилей для принтера")
    mode.add_argument("--slice-file", metavar="3MF|STL", help="нарезать файл без CRM (нужны --machine, --process, --filament)")
    mode.add_argument("--inspect-file", metavar="3MF|STL", help="столы, модели и размеры файла без нарезки")
    parser.add_argument("--out", metavar="PATH", help="куда сохранить результат --slice-file")
    parser.add_argument("--machine", help="профиль принтера для --slice-file")
    parser.add_argument("--process", help="профиль печати для --slice-file")
    parser.add_argument("--filament", action="append", default=[], help="профиль пластика для --slice-file (по слотам, можно несколько)")
    parser.add_argument("--plate", type=int, default=0, help="стол для --slice-file (0 — все)")
    parser.add_argument("--objects", metavar="ID,ID", help="нарезать только эти модели (id из --inspect-file)")
    parser.add_argument("--set", action="append", default=[], metavar="КЛЮЧ=ЗНАЧЕНИЕ",
                        help="заменить параметр печати для --slice-file, например sparse_infill_density=8%%")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", stream=sys.stderr)

    if args.new_key:
        key = "qsl_" + secrets.token_hex(32)
        print("Ключ агента нарезки (вставьте в CRM, больше нигде не хранится):")
        print(f"  {key}")
        print("Строка для config.toml на сервере агента:")
        print(f'  api_key_sha256 = "{hashlib.sha256(key.encode()).hexdigest()}"')
        return 0

    try:
        cfg = load_config(Path(args.config))
    except ConfigError as e:
        print(f"Ошибка настроек: {e}", file=sys.stderr)
        return 2
    profiles = ProfileLibrary(cfg.system_profiles_dir)

    if args.check:
        counts = profiles.counts()
        print(f"Агент: {__version__}")
        print(f"Слайсер: {detect_version(cfg)}")
        print(f"Профили: принтеров: {counts['machines']}, печати: {counts['processes']}, пластиков: {counts['filaments']}")
        return 0

    if args.profiles is not None:
        if not args.profiles:
            for m in profiles.machines():
                print(m["name"])
            return 0
        try:
            data = profiles.for_machine(args.profiles)
        except JobError as e:
            print(str(e), file=sys.stderr)
            return 1
        print("Печать:")
        for p in data["processes"]:
            print(f"  {p['name']}")
        print("Пластики:")
        for f in data["filaments"]:
            print(f"  {f['name']}  [{f['type']}]")
        return 0

    if args.slice_file:
        return slice_file(cfg, profiles, args)

    if args.inspect_file:
        return inspect_file(cfg, profiles, args.inspect_file)

    return serve(cfg, profiles)


def _run_once(cfg, profiles: ProfileLibrary, source: Path, params: JobParams | None, kind: str):
    """Одно задание тем же путём, что и задание из CRM, во временном рабочем каталоге: (запись, каталог)."""
    cfg.work_dir.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="check-", dir=cfg.work_dir))
    store = JobStore(replace(cfg, work_dir=tmp, max_queue=1), profiles)
    with open(source, "rb") as fh:
        job = store.create(params, fh, source.stat().st_size, kind=kind)
    store.run_next()
    return store.get(job["job_id"]), store, tmp


def slice_file(cfg, profiles: ProfileLibrary, args) -> int:
    """Проверка нарезки на сервере тем же путём, что и задание из CRM."""
    source = Path(args.slice_file)
    out = Path(args.out) if args.out else source.with_name(source.stem + ".gcode.3mf")
    overrides = {}
    for item in args.set:
        key, sep, value = item.partition("=")
        if not sep or not key.strip():
            print(f"Неверный --set «{item}»: нужен вид КЛЮЧ=ЗНАЧЕНИЕ, например sparse_infill_density=8%.", file=sys.stderr)
            return 1
        overrides[key.strip()] = value.strip()
    try:
        objects = [int(x) for x in (args.objects or "").replace(" ", "").split(",") if x]
    except ValueError:
        print("Неверный --objects: номера моделей через запятую, например 198,199.", file=sys.stderr)
        return 1
    params = JobParams(machine=args.machine or "", process=args.process or "", filaments=list(args.filament),
                       plate=args.plate, overrides=overrides, objects=objects)
    tmp = None
    try:
        rec, store, tmp = _run_once(cfg, profiles, source, params, "slice")
        if rec["status"] != "done":
            print(f"Нарезка не удалась: {rec.get('error')}", file=sys.stderr)
            if rec.get("log_tail"):
                print(rec["log_tail"], file=sys.stderr)
            return 1
        shutil.copyfile(store.result_path(rec["job_id"]), out)
    except (JobError, OSError) as e:
        print(f"Нарезка не удалась: {e}", file=sys.stderr)
        return 1
    finally:
        if tmp is not None:
            shutil.rmtree(tmp, ignore_errors=True)
    print(f"Результат: {out}")
    for key, value in overrides.items():
        print(f"Изменено: {key} = {value}")
    if objects:
        print(f"Модели: {', '.join(str(i) for i in objects)}")
    print(json.dumps(rec["result"], ensure_ascii=False, indent=2))
    return 0


def inspect_file(cfg, profiles: ProfileLibrary, path: str) -> int:
    """Столы и модели файла без нарезки — то же, что POST /v1/inspect."""
    tmp = None
    try:
        rec, _, tmp = _run_once(cfg, profiles, Path(path), None, "inspect")
    except (JobError, OSError) as e:
        print(f"Просмотр не удался: {e}", file=sys.stderr)
        return 1
    finally:
        if tmp is not None:
            shutil.rmtree(tmp, ignore_errors=True)
    if rec["status"] != "done":
        print(f"Просмотр не удался: {rec.get('error')}", file=sys.stderr)
        return 1
    print(json.dumps(rec["result"], ensure_ascii=False, indent=2))
    return 0


def serve(cfg, profiles: ProfileLibrary) -> int:
    version = detect_version(cfg)
    store = JobStore(cfg, profiles)
    server = make_server(cfg, store, profiles, version)
    stop = threading.Event()
    store.start(stop)

    def on_signal(signum, frame):  # noqa: ARG001
        stop.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    counts = profiles.counts()
    mode = (f"до {cfg.workers} заданий по нагрузке (процессор < {cfg.cpu_limit_percent}%, "
            f"свободно ≥ {cfg.min_free_memory_mb} МБ)" if cfg.auto_workers else f"одновременных заданий: {cfg.workers}")
    log.info("Агент нарезки %s слушает %s:%d; %s; принтеров в профилях: %d; %s; просмотры %s.",
             __version__, cfg.listen_host, cfg.listen_port, version, counts["machines"], mode,
             "в своём потоке" if cfg.inspect_lane else "в общей очереди")
    try:
        server.serve_forever()
    finally:
        stop.set()
        store.wake.set()
        server.server_close()
    log.info("Агент нарезки остановлен.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
