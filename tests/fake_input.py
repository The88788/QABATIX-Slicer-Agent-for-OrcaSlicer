"""Входные 3MF для тестов: проектный (OrcaSlicer/Bambu Studio, со столами) и простой."""
import zipfile
from pathlib import Path

import fake_png

MODEL_NS = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"


def _mesh() -> str:
    return ('<mesh><vertices><vertex x="0" y="0" z="0"/><vertex x="1" y="0" z="0"/><vertex x="0" y="1" z="0"/></vertices>'
            '<triangles><triangle v1="0" v2="1" v3="2"/></triangles></mesh>')


def project(path: Path, with_images=True) -> Path:
    """2 стола. Стол 1 «Большие»: Ёлка (id 176, слоты 1 и 2 — часть другого цвета), Звезда ×2 (id 198, 199).
    Стол 2: Ствол (id 187, слот 3)."""
    settings = """<?xml version="1.0" encoding="UTF-8"?>
<config>
  <object id="2">
    <metadata key="name" value="Ёлка.stl"/>
    <metadata key="extruder" value="1"/>
    <part id="1" subtype="normal_part"><metadata key="name" value="Ёлка"/></part>
    <part id="3" subtype="normal_part"><metadata key="name" value="Шар"/><metadata key="extruder" value="2"/></part>
  </object>
  <object id="4">
    <metadata key="name" value="Звезда"/>
    <metadata key="extruder" value="1"/>
    <part id="5" subtype="normal_part"><metadata key="name" value="Звезда"/></part>
  </object>
  <object id="6">
    <metadata key="name" value="Ствол"/>
    <metadata key="extruder" value="3"/>
  </object>
  <plate>
    <metadata key="plater_id" value="1"/>
    <metadata key="plater_name" value="Большие"/>
    <model_instance><metadata key="object_id" value="2"/><metadata key="instance_id" value="0"/><metadata key="identify_id" value="176"/></model_instance>
    <model_instance><metadata key="object_id" value="4"/><metadata key="instance_id" value="0"/><metadata key="identify_id" value="198"/></model_instance>
    <model_instance><metadata key="object_id" value="4"/><metadata key="instance_id" value="1"/><metadata key="identify_id" value="199"/></model_instance>
  </plate>
  <plate>
    <metadata key="plater_id" value="2"/>
    <metadata key="plater_name" value=""/>
    <model_instance><metadata key="object_id" value="6"/><metadata key="instance_id" value="0"/><metadata key="identify_id" value="187"/></model_instance>
  </plate>
</config>
"""
    model = (f'<?xml version="1.0" encoding="UTF-8"?><model unit="millimeter" xmlns="{MODEL_NS}"><resources>'
             f'<object id="2" type="model">{_mesh()}</object><object id="4" type="model">{_mesh()}</object>'
             f'<object id="6" type="model">{_mesh()}</object></resources>'
             '<build><item objectid="2"/><item objectid="4"/><item objectid="6"/></build></model>')
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("3D/3dmodel.model", model)
        z.writestr("Metadata/model_settings.config", settings)
        if with_images:
            z.writestr("Metadata/pick_1.png", fake_png.pick(100, 100, {176: (0, 0, 10, 10), 198: (50, 50, 60, 60), 199: (80, 0, 90, 10)}))
            z.writestr("Metadata/plate_1.png", b"\x89PNG plate 1")
            z.writestr("Metadata/top_1.png", b"\x89PNG top 1")
    return path


def plain(path: Path) -> Path:
    """Простой 3MF: Кубик ×2 (build 1 и 3) и Шар (build 2)."""
    model = (f'<?xml version="1.0" encoding="UTF-8"?>\n<model unit="millimeter" xmlns="{MODEL_NS}">\n<resources>\n'
             f'<object id="1" name="Кубик" type="model">{_mesh()}</object>\n'
             f'<object id="2" name="Шар" type="model">{_mesh()}</object>\n'
             '</resources>\n<build>\n<item objectid="1" transform="1 0 0 0 1 0 0 0 1 10 10 0"/>\n'
             '<item objectid="2"/>\n<item objectid="1" transform="1 0 0 0 1 0 0 0 1 50 50 0"></item>\n</build>\n</model>\n')
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("3D/3dmodel.model", model)
    return path
