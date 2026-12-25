"""Fit a straight line to a calibrated series of temperature observations."""
import csv
import json
from pathlib import Path
import platform
from statistics import linear_regression


p = json.loads(Path("input.json").read_text(encoding="utf-8"))
if p["series"] not in ("warm.csv", "cool.csv"):
    raise ValueError("Select a registered series")
with Path(p["series"]).open(encoding="utf-8", newline="") as stream:
    rows = list(csv.DictReader(stream))
times = [float(r["time_s"]) for r in rows]
values = [p["gain"] * float(r["temperature_C"]) + p["offset"] for r in rows]
slope, intercept = linear_regression(times, values)
fit = [[t, intercept + slope * t] for t in times]
with Path("fit.csv").open("x", encoding="utf-8", newline="") as stream:
    writer = csv.writer(stream)
    writer.writerow(["time_s", "fitted_C"])
    writer.writerows(fit)
result = {
    "version": platform.python_version(),
    "metrics": {"prediction": intercept + slope * p["horizon"], "rate": slope},
    "curves": {"observations": list(zip(times, values)), "fit": fit},
    "matrices": {"normal": [[len(times), sum(times)], [sum(times), sum(t*t for t in times)]]},
}
Path("result.json").write_text(json.dumps(result, allow_nan=False), encoding="utf-8")
