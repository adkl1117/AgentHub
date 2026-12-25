"""Linear slope elements for an Euler–Bernoulli beam with an end load."""
import csv
import json
from pathlib import Path

import KratosMultiphysics as KM


p = json.loads(Path("input.json").read_text(encoding="utf-8"))
n = p["elements"]
dx = p["length"] / n
# Minimise the discretised bending energy minus F * integral(theta dx).
# theta(0) = 0 is eliminated. The free tip gets half a cell of load.
k = p["young"] * p["inertia"] / dx
stiffness = KM.CompressedMatrix(n, n)
moment = KM.Vector(n, p["force"] * dx)
moment[n - 1] *= 0.5
for i in range(n):
    stiffness[i, i] = 2 * k if i < n - 1 else k
    if i:
        stiffness[i, i - 1] = -k
        stiffness[i - 1, i] = -k
theta = KM.Vector(n, 0.0)
if not KM.SkylineLUFactorizationSolver().Solve(stiffness, theta, moment):
    raise ArithmeticError("Kratos could not solve the slope system")

points = [[0.0, 0.0]]
for i in range(n):
    left = theta[i - 1] if i else 0.0
    points.append([(i + 1) * dx, points[-1][1] + dx * (left + theta[i]) / 2])
with Path("deflection.csv").open("x", encoding="utf-8", newline="") as stream:
    writer = csv.writer(stream)
    writer.writerow(["x_mm", "deflection_mm"])
    writer.writerows(points)
result = {
    "version": KM.Kernel.Version(),
    "metrics": {"tip": points[-1][1], "slope": theta[n - 1]},
    "curves": {"deflection": points},
}
Path("result.json").write_text(json.dumps(result, allow_nan=False), encoding="utf-8")
