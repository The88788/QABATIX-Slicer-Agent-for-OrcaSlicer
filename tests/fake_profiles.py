"""Маленькое дерево системных профилей в формате OrcaSlicer resources/profiles."""

import json
from pathlib import Path

KOBRA = "Anycubic Kobra X 0.4 nozzle"


def _put(root: Path, vendor: str, kind: str, data: dict, file: str | None = None) -> None:
    folder = root / vendor / kind
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{file or data['name']}.json").write_text(json.dumps(data), encoding="utf-8")


def build(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "Anycubic.json").write_text('{"name": "Anycubic", "version": "02.04.00.12"}', encoding="utf-8")
    # машины
    _put(root, "Anycubic", "machine", {"type": "machine", "name": "fdm_machine_common", "from": "system", "instantiation": "false",
                                       "gcode_flavor": "marlin", "printable_height": "250", "nozzle_diameter": ["0.4"]})
    _put(root, "Anycubic", "machine", {"type": "machine_model", "name": "Anycubic Kobra X", "nozzle_diameter": "0.4"})
    _put(root, "Anycubic", "machine", {"type": "machine", "name": KOBRA, "inherits": "fdm_machine_common", "from": "system",
                                       "instantiation": "true", "printer_model": "Anycubic Kobra X", "printer_variant": "0.4",
                                       "gcode_flavor": "klipper", "printable_area": ["0x0", "260x0", "260x260", "0x260"],
                                       # так в настоящем профиле Kobra X: CLI OrcaSlicer отвергает 0 (допустимо 10–18)
                                       "retraction_distances_when_cut": ["0"], "enable_long_retraction_when_cut": "0"})
    _put(root, "Anycubic", "machine", {"type": "machine", "name": "Anycubic Kobra 3 0.4 nozzle", "inherits": "fdm_machine_common",
                                       "from": "system", "instantiation": "true", "printer_model": "Anycubic Kobra 3"})
    # другой производитель с тем же именем базового профиля
    _put(root, "Creality", "machine", {"type": "machine", "name": "fdm_machine_common", "instantiation": "false", "gcode_flavor": "reprap"})
    # процессы
    _put(root, "Anycubic", "process", {"type": "process", "name": "fdm_process_common", "instantiation": "false",
                                       "layer_height": "0.2", "sparse_infill_density": "15%", "enable_support": "0"})
    _put(root, "Anycubic", "process", {"type": "process", "name": f"0.20mm Standard @{KOBRA}", "inherits": "fdm_process_common",
                                       "instantiation": "true", "compatible_printers": [KOBRA]})
    _put(root, "Anycubic", "process", {"type": "process", "name": f"0.12mm Fine @{KOBRA}", "inherits": f"0.20mm Standard @{KOBRA}",
                                       "instantiation": "true", "layer_height": "0.12", "compatible_printers": [KOBRA]})
    _put(root, "Anycubic", "process", {"type": "process", "name": "0.20mm Standard @Anycubic Kobra 3", "inherits": "fdm_process_common",
                                       "instantiation": "true", "compatible_printers": ["Anycubic Kobra 3 0.4 nozzle"]})
    # пластики: наследование через общую библиотеку
    _put(root, "OrcaFilamentLibrary", "filament", {"type": "filament", "name": "fdm_filament_common", "instantiation": "false",
                                                   "filament_density": ["1.24"], "filament_type": ["PLA"]})
    _put(root, "OrcaFilamentLibrary", "filament", {"type": "filament", "name": "Generic PETG @System", "inherits": "fdm_filament_common",
                                                   "instantiation": "true", "filament_type": ["PETG"], "compatible_printers": []})
    _put(root, "Anycubic", "filament", {"type": "filament", "name": "Anycubic Generic PLA", "inherits": "fdm_filament_common",
                                        "instantiation": "false", "filament_vendor": ["Anycubic"]})
    _put(root, "Anycubic", "filament", {"type": "filament", "name": f"Anycubic PLA @{KOBRA}", "inherits": "Anycubic Generic PLA",
                                        "instantiation": "true", "compatible_printers": [KOBRA]})
    _put(root, "Anycubic", "filament", {"type": "filament", "name": "Anycubic PLA @Anycubic Kobra 3", "inherits": "Anycubic Generic PLA",
                                        "instantiation": "true", "compatible_printers": ["Anycubic Kobra 3 0.4 nozzle"]})
    # профиль чужого принтера: совместимость задана только условием — не показывать
    _put(root, "Prusa", "process", {"type": "process", "name": "0.05mm DETAIL @CORE One 0.25", "inherits": "",
                                    "instantiation": "true", "layer_height": "0.05",
                                    "compatible_printers_condition": "printer_notes=~/.*PRINTER_MODEL_COREONE.*/"})
    # файл с BOM (так сохранены некоторые профили OrcaSlicer)
    folder = root / "Anycubic" / "process"
    (folder / "bom.json").write_bytes(b"\xef\xbb\xbf" + json.dumps({"type": "process", "name": f"0.28mm Draft @{KOBRA}",
        "inherits": "fdm_process_common", "instantiation": "true", "compatible_printers": [KOBRA]}).encode("utf-8"))
    # битый файл не должен ломать список
    (root / "Anycubic" / "filament" / "broken.json").write_text("{not json", encoding="utf-8")
    return root
