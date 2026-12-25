"""Local, trusted solver profiles for a fixed-end axial bar (mm, mm², MPa, N).

Only the agenthub administrator edits home/config/engines.json. Clients select
a profile by key and supply numbers. No client data is interpolated into code,
paths or command-line arguments. A custom Python script has full local trust.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path


_LABELS = {"python": "Python", "matlab": "MATLAB", "kratos": "Kratos", "freecad": "FreeCAD"}
_FIELDS = ("length", "area", "young", "force")


def _file(value: object, *, executable: bool = False) -> bool:
    if not isinstance(value, str) or not value or "\0" in value:
        return False
    path = Path(value)
    try:
        if not path.is_absolute() or not path.is_file():
            return False
    except (ValueError, OSError):
        return False
    if executable:
        # Windows can send batch files through cmd.exe even with shell=False.
        return (os.name != "nt" or path.suffix.lower() == ".exe") and os.access(path, os.X_OK)
    return path.suffix.lower() == ".py"


def _matlab() -> str:
    name = "matlab.exe" if os.name == "nt" else "matlab"
    for location in os.get_exec_path():
        path = str(Path(location) / name)
        if _file(path, executable=True):
            return path
    return ""


def _profiles(home: Path) -> dict[str, dict]:
    config = home / "config" / "engines.json"
    try:
        entries = json.loads(config.read_text(encoding="utf-8-sig"))
        if not isinstance(entries, dict):
            raise ValueError
    except FileNotFoundError:
        entries = {}
    except (ValueError, OSError):
        return {key: dict(available=False, label=label, executable="", reason="无法读取 engines.json")
                for key, label in _LABELS.items()}

    profiles = {}
    for key in dict.fromkeys([*_LABELS, *entries]):
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", key):
            continue
        entry = entries.get(key, {})
        custom = key not in _LABELS
        allowed = {"executable", "label", "script"} if custom else {"executable"}
        reason = ""
        if not isinstance(entry, dict) or set(entry) - allowed:
            entry, reason = {}, "engines.json 配置项无效"
        exe = entry.get("executable", sys.executable if key == "python" else "")
        if key == "matlab" and "executable" not in entry:
            exe = _matlab()
        label = _LABELS.get(key, entry.get("label", key))
        if not isinstance(label, str) or not label.strip():
            label, reason = key, "引擎名称无效"
        if not _file(exe, executable=True):
            reason = reason or "请在 config/engines.json 配置可执行文件的绝对路径"
        if custom and not _file(entry.get("script")):
            reason = reason or "请配置受信任的 .py 脚本绝对路径"
        profiles[key] = dict(available=not reason, reason=reason, label=label,
                             executable=exe if isinstance(exe, str) else "", script=entry.get("script"))
    return profiles


def catalog(home: Path) -> dict[str, dict]:
    """Report configured files without running potentially expensive executables."""
    return {key: {k: v for k, v in profile.items() if k != "script"}
            for key, profile in _profiles(home).items()}


def prepare(home: Path, engine: str, folder: Path, params: dict) -> list[str]:
    """Prepare a fresh job directory. Run argv with cwd=folder and shell=False."""
    profile = _profiles(home).get(engine) if isinstance(engine, str) else None
    if not profile or not profile["available"]:
        raise ValueError(profile["reason"] if profile else "未知引擎")
    if not isinstance(params, dict) or set(params) != set(_FIELDS):
        raise ValueError("需要 length, area, young, force 四个参数")
    values = {}
    for field in _FIELDS:
        value = params[field]
        if type(value) not in (int, float) or not 0 < value <= sys.float_info.max:
            raise ValueError(f"{field} 必须是有限正数")
        values[field] = float(value)
    if any(path.name != "manifest.json" for path in folder.iterdir()):
        raise ValueError("求解目录已包含其他文件")
    with (folder / "input.json").open("x", encoding="utf-8") as stream:
        json.dump(values, stream, allow_nan=False)
    exe = profile["executable"]
    if engine == "matlab":
        with (folder / "agenthub_bar.m").open("x", encoding="utf-8") as stream:
            stream.write(_MATLAB)
        return [exe, "-sd", str(folder.absolute()), "-batch", "agenthub_bar"]
    script = profile["script"]
    if engine in _SOLVERS:
        script = "agenthub_bar.py"
        with (folder / script).open("x", encoding="utf-8") as stream:
            stream.write(_BEGIN + _SOLVERS[engine] + _END)
    return [exe, "-I", "-B", script]


_BEGIN = """
import json
import math
import platform
from pathlib import Path

p = json.loads(Path("input.json").read_text(encoding="utf-8"))
L, A, E, F = (p[k] for k in ("length", "area", "young", "force"))
n = 8
"""

_END = """
if not math.isfinite(value) or value <= 0:
    raise ArithmeticError("Invalid bar displacement")
with Path("result.json").open("x", encoding="utf-8") as stream:
    json.dump({"value": value, "version": version}, stream, allow_nan=False)
"""

_SOLVERS = {
    "python": """
# Eliminate fixed DOF 0. Solve the reduced tridiagonal stiffness system.
k = E * A / (L / n)
diag = [2 * k] * (n - 1) + [k]
rhs = [0.0] * (n - 1) + [F]
for i in range(1, n):
    factor = -k / diag[i - 1]
    diag[i] += factor * k
    rhs[i] -= factor * rhs[i - 1]
u = [0.0] * n
u[-1] = rhs[-1] / diag[-1]
for i in range(n - 2, -1, -1):
    u[i] = (rhs[i] + k * u[i + 1]) / diag[i]
value, version = u[-1], platform.python_version()
""",
    "kratos": """
import KratosMultiphysics as KM
k = E * A / (L / n)
K = KM.CompressedMatrix(n, n)
for i in range(n):
    K[i, i] = 2 * k if i < n - 1 else k
    if i:
        K[i - 1, i] = K[i, i - 1] = -k
u, rhs = KM.Vector(n, 0.0), KM.Vector(n, 0.0)
rhs[n - 1] = F
if not KM.SkylineLUFactorizationSolver().Solve(K, u, rhs):
    raise ArithmeticError("Kratos solve failed")
value, version = u[n - 1], KM.Kernel.Version()
""",
    "freecad": """
import FreeCAD
import Part
side = math.sqrt(A)
solid = Part.makeBox(L, side, side)
if not solid.isValid():
    raise ValueError("Invalid bar geometry")
section = solid.Volume / L
value, version = F * L / (E * section), ".".join(FreeCAD.Version()[:3])
""",
}

_MATLAB = r"""
p = jsondecode(fileread('input.json'));
n = 8;
k = p.young * p.area / (p.length / n);
K = zeros(n+1);
for i = 1:n
    K(i:i+1,i:i+1) = K(i:i+1,i:i+1) + k * [1 -1; -1 1];
end
rhs = zeros(n,1);
rhs(end) = p.force;
u = K(2:end,2:end) \ rhs;
assert(isfinite(u(end)) && u(end)>0, 'Invalid bar displacement');
result = struct('value',u(end),'version',version());
fid = fopen('result.json','w');
fprintf(fid,'%s',jsonencode(result));
assert(fclose(fid)==0, 'Cannot write result.json');
"""
