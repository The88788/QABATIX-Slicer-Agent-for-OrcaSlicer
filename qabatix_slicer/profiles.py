"""Системные профили OrcaSlicer (resources/profiles): список для CRM и сборка полного профиля для CLI.

Формат каталога: <root>/<Производитель>/{machine,process,filament}/*.json, у профиля есть "name",
"type", необязательный "inherits" (имя родителя) и "instantiation" ("true" — профиль можно выбрать).
Родитель ищется сначала у того же производителя, затем в OrcaFilamentLibrary, затем у любого.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path

from .errors import JobError

log = logging.getLogger("qabatix_slicer")

KINDS = ("machine", "process", "filament")
_KIND_RU = {"machine": "принтера", "process": "печати", "filament": "пластика"}
_LIBRARY = "OrcaFilamentLibrary"
_MAX_DEPTH = 20


class ProfileError(JobError):
    """Неверный выбор профиля в задании."""


@dataclass(frozen=True)
class _Entry:
    vendor: str
    kind: str
    name: str
    data: dict


# Допустимые границы, которые CLI OrcaSlicer проверяет строже графического режима. Некоторые
# системные профили (например, Anycubic Kobra X) содержат значения вне них; такой ключ убирается,
# и слайсер берёт своё значение по умолчанию.
CLI_RANGES: dict[str, tuple[float, float]] = {
    "retraction_distances_when_cut": (10, 18),
}


def cli_safe(profile: dict) -> dict:
    """Убирает из профиля значения, которые CLI OrcaSlicer отвергнет как вне допустимых границ."""
    for key, (low, high) in CLI_RANGES.items():
        value = profile.get(key)
        if value is None:
            continue
        for item in value if isinstance(value, list) else [value]:
            try:
                number = float(item)
            except (TypeError, ValueError):
                continue  # "nil" и подобное — не число, слайсер подставит своё
            if not low <= number <= high:
                del profile[key]
                break
    return profile


class ProfileLibrary:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self._by_vendor: dict[tuple[str, str, str], _Entry] = {}
        self._any: dict[tuple[str, str], _Entry] = {}
        self._selectable: dict[tuple[str, str], _Entry] = {}
        self._flat: dict[tuple[str, str, str], dict] = {}
        self._scan()

    # --- загрузка ---

    def _scan(self) -> None:
        if not self.root.is_dir():
            log.warning("Каталог системных профилей не найден: %s", self.root)
            return
        skipped: list[str] = []
        for vendor_dir in sorted(p for p in self.root.iterdir() if p.is_dir()):
            for kind in KINDS:
                folder = vendor_dir / kind
                if not folder.is_dir():
                    continue
                for file in sorted(folder.rglob("*.json")):
                    try:
                        data = json.loads(file.read_text(encoding="utf-8-sig"))
                    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                        skipped.append(f"{vendor_dir.name}/{kind}/{file.name}")
                        continue
                    if not isinstance(data, dict) or not isinstance(data.get("name"), str):
                        continue
                    if data.get("type", kind) != kind:
                        continue  # например, machine_model — описание модели, не профиль
                    entry = _Entry(vendor_dir.name, kind, data["name"], data)
                    self._by_vendor.setdefault((entry.vendor, kind, entry.name), entry)
                    self._any.setdefault((kind, entry.name), entry)
                    if str(data.get("instantiation", "")).lower() == "true":
                        self._selectable.setdefault((kind, entry.name), entry)
        if skipped:
            log.warning("Профилей пропущено (файл не читается): %d, например %s", len(skipped), skipped[0])

    # --- сборка ---

    def _parent(self, child: _Entry, name: str) -> _Entry | None:
        return (
            self._by_vendor.get((child.vendor, child.kind, name))
            or self._by_vendor.get((_LIBRARY, child.kind, name))
            or self._any.get((child.kind, name))
        )

    def _flatten(self, entry: _Entry) -> dict:
        key = (entry.vendor, entry.kind, entry.name)
        if key not in self._flat:
            self._flat[key] = self._build(entry)
        return json.loads(json.dumps(self._flat[key]))  # копия: задание может менять параметры

    def _build(self, entry: _Entry) -> dict:
        chain = [entry]
        seen = {(entry.vendor, entry.name)}
        while chain[-1].data.get("inherits"):
            parent = self._parent(chain[-1], str(chain[-1].data["inherits"]))
            if parent is None:
                raise ProfileError(f"Профиль {_KIND_RU[entry.kind]} «{entry.name}» неполный: не найден родитель «{chain[-1].data['inherits']}».")
            if (parent.vendor, parent.name) in seen or len(chain) > _MAX_DEPTH:
                raise ProfileError(f"Профиль {_KIND_RU[entry.kind]} «{entry.name}»: зацикленное наследование.")
            seen.add((parent.vendor, parent.name))
            chain.append(parent)
        result: dict = {}
        for item in reversed(chain):
            result.update(item.data)
        result.pop("inherits", None)
        result["name"] = entry.name
        result["type"] = entry.kind
        result["from"] = "User"
        result["instantiation"] = "true"
        return result

    def _get(self, kind: str, name: str) -> _Entry:
        entry = self._selectable.get((kind, name)) if isinstance(name, str) else None
        if entry is None:
            label = "Неизвестный принтер" if kind == "machine" else f"Неизвестный профиль {_KIND_RU[kind]}"
            raise ProfileError(f"{label}: «{str(name)[:120]}».")
        return entry

    def resolve(self, kind: str, name: str) -> dict:
        return self._flatten(self._get(kind, name))

    # --- списки для CRM ---

    def machines(self) -> list[dict]:
        out = []
        for (kind, name), entry in self._selectable.items():
            if kind != "machine":
                continue
            out.append({
                "name": name,
                "vendor": entry.vendor,
                "model": str(entry.data.get("printer_model", "")),
                "nozzle": str(entry.data.get("printer_variant", "")),
            })
        return sorted(out, key=lambda m: (m["vendor"].lower(), m["name"].lower()))

    @staticmethod
    def _compatible(profile: dict, machine: str) -> tuple[bool, bool]:
        """(подходит, именно для этого принтера)."""
        printers = profile.get("compatible_printers") or []
        if printers:
            return machine in printers, True
        # Совместимость задана только условием (например, профили Prusa) — условия не вычисляются,
        # такой профиль считается чужим. Общие профили @System не имеют ни списка, ни условия.
        if str(profile.get("compatible_printers_condition") or "").strip():
            return False, False
        return True, False

    def for_machine(self, machine: str) -> dict:
        self._get("machine", machine)
        processes, filaments = [], []
        for (kind, name), entry in self._selectable.items():
            if kind == "machine":
                continue
            try:
                profile = self._flatten(entry)
            except ProfileError:
                continue
            ok, specific = self._compatible(profile, machine)
            if not ok:
                continue
            if kind == "process":
                processes.append({"name": name})
            else:
                types = profile.get("filament_type") or [""]
                ftype = types[0] if isinstance(types, list) else str(types)
                filaments.append({"name": name, "type": ftype, "vendor": entry.vendor, "specific": specific})
        processes.sort(key=lambda p: p["name"].lower())
        filaments.sort(key=lambda f: (not f["specific"], f["name"].lower()))
        return {"machine": machine, "processes": processes, "filaments": filaments}

    def counts(self) -> dict:
        kinds = [kind for kind, _ in self._selectable]
        return {"machines": kinds.count("machine"), "processes": kinds.count("process"), "filaments": kinds.count("filament")}

    # --- файлы для задания ---

    def write_job_profiles(
        self, dest: Path, machine: str, process: str, filaments: list[str], overrides: dict[str, str]
    ) -> tuple[Path, Path, list[Path]]:
        m = self.resolve("machine", machine)
        p = self.resolve("process", process)
        if not self._compatible(p, machine)[0]:
            raise ProfileError(f"Профиль печати «{process}» не подходит к принтеру «{machine}».")
        if not filaments:
            raise ProfileError("Не выбран ни один пластик (filament) для слотов модели.")
        fs = []
        for name in filaments:
            f = self.resolve("filament", name)
            if not self._compatible(f, machine)[0]:
                raise ProfileError(f"Профиль пластика «{name}» не подходит к принтеру «{machine}».")
            fs.append(f)
        for key, value in overrides.items():
            if key not in p or key in ("name", "type", "from", "inherits", "instantiation", "compatible_printers"):
                raise ProfileError(f"Неизвестный параметр печати: «{key[:80]}».")
            p[key] = value
        dest = Path(dest)
        dest.mkdir(parents=True, exist_ok=True)

        def write(name: str, data: dict) -> Path:
            path = dest / name
            path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            return path

        return (
            write("machine.json", cli_safe(m)),
            write("process.json", cli_safe(p)),
            [write(f"filament_{i}.json", cli_safe(f)) for i, f in enumerate(fs, start=1)],
        )
