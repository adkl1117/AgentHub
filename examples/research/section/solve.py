"""Measure a FreeCAD rectangular solid aligned with the X axis."""
import csv
import json
from pathlib import Path

import FreeCAD
import Part


p = json.loads(Path("input.json").read_text(encoding="utf-8"))
solid = Part.makeBox(p["length"], p["width"], p["height"])
if not solid.isValid():
    raise ValueError("Invalid box")
dimensions = solid.BoundBox
area = solid.Volume / dimensions.XLength
inertia = area * dimensions.ZLength**2 / 12
with Path("section.csv").open("x", encoding="utf-8", newline="") as stream:
    csv.writer(stream).writerow([dimensions.XLength, area])
result = {
    "version": ".".join(FreeCAD.Version()[:3]),
    "metrics": {"area": area, "inertia": inertia, "volume": solid.Volume},
}
Path("result.json").write_text(json.dumps(result, allow_nan=False), encoding="utf-8")
