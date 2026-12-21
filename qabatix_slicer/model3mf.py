"""Столы и модели входного файла (без слайсера) и выбор моделей для нарезки.

Номер модели (`id`):
- проектный 3MF OrcaSlicer или Bambu Studio — `identify_id` из Metadata/model_settings.config; его же
  принимает `--skip-objects` и им же залиты модели на Metadata/pick_N.png;
- простой 3MF — порядковый номер в <build> (с 1); выбор делается правкой <build>;
- STL — одна модель с номером 1.
"""

from __future__ import annotations

import json
import re
import shutil
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from .errors import JobError
from .profiles import cli_safe

SETTINGS = "Metadata/model_settings.config"
PROJECT = "Metadata/project_settings.config"
_MAX_XML = 8 * 1024 * 1024
_ITEM = re.compile(rb"<item\b[^>]*?/>|<item\b[^>]*?>.*?</item>", re.S)


def describe(path: Path, fmt: str) -> dict:
    """{"kind": project|plain|stl, "plates": [{index, name}], "objects": [{id, name, plate, copy, slots}]}."""
    if fmt == "stl":
        return {"kind": "stl", "plates": [{"index": 1, "name": ""}],
                "objects": [{"id": 1, "name": "STL", "plate": 1, "copy": 0, "slots": [1]}]}
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            if SETTINGS in names:
                project = _project(z)
                if project is not None:
                    return project
            return _plain(z, names)
    except (zipfile.BadZipFile, ET.ParseError, OSError) as e:
        raise JobError(f"Файл 3MF повреждён: {str(e)[:200]}") from None


def _meta(el: ET.Element) -> dict:
    return {m.get("key"): m.get("value") or "" for m in el.findall("metadata") if m.get("key")}


def _int(value, default=0) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _project(z: zipfile.ZipFile) -> dict | None:
    info = z.getinfo(SETTINGS)
    if info.file_size > _MAX_XML:
        raise JobError("Служебный файл 3MF (model_settings.config) слишком большой.")
    root = ET.fromstring(z.read(info))
    objects = {}
    for o in root.findall("object"):
        meta = _meta(o)
        slots = {_int(meta.get("extruder"), 1) or 1}
        for part in o.findall("part"):
            ex = _int(_meta(part).get("extruder"))
            if ex > 0:
                slots.add(ex)
        objects[o.get("id")] = {"name": meta.get("name") or f"Модель {o.get('id')}", "slots": sorted(slots)}
    plates, out = [], []
    for n, plate in enumerate(root.findall("plate"), start=1):
        meta = _meta(plate)
        index = _int(meta.get("plater_id"), n) or n
        plates.append({"index": index, "name": meta.get("plater_name", "")})
        for inst in plate.findall("model_instance"):
            im = _meta(inst)
            ident = _int(im.get("identify_id"), -1)
            obj = objects.get(im.get("object_id"))
            if ident < 0 or obj is None:
                continue
            out.append({"id": ident, "name": obj["name"], "plate": index, "copy": _int(im.get("instance_id")),
                        "slots": list(obj["slots"])})
    if not out:
        return None  # нет номеров моделей — разбираем как простой 3MF
    return {"kind": "project", "plates": plates, "objects": out}


def project_instances(z: zipfile.ZipFile) -> list[dict]:
    """Модели проектного 3MF (открытого zip) с номерами identify_id; пусто, если номеров нет."""
    project = _project(z)
    return project["objects"] if project else []


def _model_entry(names: set[str]) -> str:
    if "3D/3dmodel.model" in names:
        return "3D/3dmodel.model"
    for n in sorted(names):
        if n.startswith("3D/") and n.endswith(".model") and "/Objects/" not in n:
            return n
    raise JobError("В файле 3MF нет модели (3D/3dmodel.model).")


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _plain(z: zipfile.ZipFile, names: set[str]) -> dict:
    entry = _model_entry(names)
    objects: dict[str, str] = {}
    items: list[str] = []
    with z.open(entry) as fh:
        for event, el in ET.iterparse(fh, events=("start", "end")):
            tag = _local(el.tag)
            if event == "start":
                if tag == "object" and el.get("id"):
                    objects[el.get("id")] = el.get("name") or ""
                elif tag == "item" and el.get("objectid"):
                    items.append(el.get("objectid"))
            elif tag in ("mesh", "vertices", "triangles", "object", "components"):
                el.clear()  # сетка может быть огромной — память не держим
    copies: dict[str, int] = {}
    out = []
    for n, oid in enumerate(items, start=1):
        out.append({"id": n, "name": objects.get(oid) or f"Модель {n}", "plate": 1, "copy": copies.get(oid, 0), "slots": [1]})
        copies[oid] = copies.get(oid, 0) + 1
    if not out:
        raise JobError("В файле 3MF нет моделей на столе (<build> пуст).")
    return {"kind": "plain", "plates": [{"index": 1, "name": ""}], "objects": out}


def select(described: dict, ids: list[int]) -> dict:
    """Выбор моделей: {"plate", "keep", "skip"} — skip: номера остальных моделей того же стола."""
    if not ids:
        raise JobError("Не выбрано ни одной модели (objects).")
    by_id = {o["id"]: o for o in described["objects"]}
    for i in ids:
        if i not in by_id:
            raise JobError(f"Нет модели с номером {i} в файле.")
    plates = {by_id[i]["plate"] for i in ids}
    if len(plates) > 1:
        raise JobError("Выбранные модели на разных столах: отправьте отдельное задание для каждого стола.")
    plate = plates.pop()
    wanted = set(ids)
    on_plate = [o["id"] for o in described["objects"] if o["plate"] == plate]
    return {"plate": plate, "keep": [i for i in on_plate if i in wanted], "skip": [i for i in on_plate if i not in wanted]}


def clean_project_settings(path: Path) -> bool:
    """Убирает из настроек внутри 3MF значения, которые CLI OrcaSlicer отвергает (см. profiles.CLI_RANGES).

    CLI проверяет настройки файла даже тогда, когда профили заданы отдельно. Например, 3MF, сохранённый
    с профилем Anycubic Kobra X, без этого не режется. Файл правится на месте: новая запись встаёт в конец
    архива, модели не перепаковываются. Возвращает True, если файл изменён.
    """
    try:
        with zipfile.ZipFile(path) as z:
            if PROJECT not in z.namelist() or z.getinfo(PROJECT).file_size > _MAX_XML:
                return False
            settings = json.loads(z.read(PROJECT).decode("utf-8-sig"))
        if not isinstance(settings, dict):
            return False
        before = len(settings)
        if len(cli_safe(settings)) == before:
            return False
        with zipfile.ZipFile(path, "a", zipfile.ZIP_DEFLATED) as z:
            z.filelist[:] = [i for i in z.filelist if i.filename != PROJECT]
            z.NameToInfo.pop(PROJECT, None)
            z.writestr(PROJECT, json.dumps(settings, ensure_ascii=False, indent=4))
        return True
    except (zipfile.BadZipFile, ValueError, RuntimeError, NotImplementedError):
        return False  # повреждённый файл: об ошибке сообщит разбор или слайсер


def color_count(path: Path) -> int | None:
    """Число цветов проектного 3MF (filament_colour); None — в файле его нет или он не читается."""
    try:
        with zipfile.ZipFile(path) as z:
            if PROJECT not in z.namelist() or z.getinfo(PROJECT).file_size > _MAX_XML:
                return None
            settings = json.loads(z.read(PROJECT).decode("utf-8-sig"))
    except (zipfile.BadZipFile, OSError, ValueError, RuntimeError, NotImplementedError):
        return None
    colors = settings.get("filament_colour") if isinstance(settings, dict) else None
    return len(colors) if isinstance(colors, list) and colors else None


def drop_project_settings(path: Path) -> None:
    """Убирает из 3MF настройки печати целиком — для копии, по которой узнаются только размеры.

    При просмотре слайсер сам берёт профиль принтера по имени из этих настроек и отвергает его значения
    (см. clean_project_settings), хотя для размеров профиль не нужен.
    """
    try:
        with zipfile.ZipFile(path, "a") as z:
            if PROJECT in z.namelist():
                z.filelist[:] = [i for i in z.filelist if i.filename != PROJECT]
                z.NameToInfo.pop(PROJECT, None)
                z.comment = z.comment  # отметить архив изменённым: оглавление запишется заново
    except (zipfile.BadZipFile, ValueError, RuntimeError, NotImplementedError):
        pass


def keep_build_items(src: Path, dst: Path, keep: list[int]) -> None:
    """Копия простого 3MF, в <build> которой остались только модели с номерами keep (сетки не трогаются)."""
    wanted = set(keep)
    try:
        with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
            entry = _model_entry(set(zin.namelist()))
            for info in zin.infolist():
                with zin.open(info) as fin, zout.open(info.filename, "w") as fout:
                    if info.filename == entry:
                        _rewrite_build(fin, fout, wanted)
                    else:
                        shutil.copyfileobj(fin, fout, 1024 * 1024)
    except (zipfile.BadZipFile, OSError) as e:
        raise JobError(f"Файл 3MF повреждён: {str(e)[:200]}") from None


def _rewrite_build(fin, fout, wanted: set[int]) -> None:
    """Потоковая копия модели: всё до <build> пишется как есть, раздел <build> правится в памяти."""
    tail = b""
    while True:
        chunk = fin.read(1024 * 1024)
        if not chunk:
            break
        buf = tail + chunk
        at = buf.find(b"<build")
        if at >= 0:
            fout.write(buf[:at])
            rest = buf[at:] + fin.read()
            counter = iter(range(1, 1 << 30))
            fout.write(_ITEM.sub(lambda m: m.group(0) if next(counter) in wanted else b"", rest))
            return
        keep = 8  # «<build» может разрезаться между кусками
        fout.write(buf[:-keep])
        tail = buf[-keep:]
    fout.write(tail)
