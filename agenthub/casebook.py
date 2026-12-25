"""Trusted local project snapshots. Clients can select a case, never its entry point."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import tempfile
import unicodedata
from pathlib import Path

from . import contracts, engines
from .backup import _check_path, _component
from .config import default_home


MAX_BYTES = 64 * 1024**2
MAX_PATHS = 512
STAMP = ".agenthub.sha256"
RESERVED = {STAMP, "input.json", "manifest.json", "result.json", "solver.log", "assessment.json"}
ENGINES = {"python", "kratos", "freecad", "matlab"}
DATA_TYPES = {
    ".json", ".csv", ".txt", ".dat", ".npy", ".npz", ".mat", ".vtu", ".vtk", ".vtp",
    ".h5", ".hdf5", ".msh", ".step", ".stp", ".mdpa", ".inp", ".tsv", ".stl",
    ".vti", ".xdmf", ".xmf", ".obj", ".png", ".jpg", ".jpeg", ".pdf", ".vtkhdf",
}


def _id(name):
    if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", name) or not _component(name):
        raise ValueError("工程 id 需以小写字母开头，限 48 位小写字母、数字、横线或下划线")
    return name


def _directory(path, create=False):
    path = Path(path).absolute()
    if path.anchor.startswith("\\\\") or ".." in path.parts:
        raise ValueError("需要本机目录，不能含上级引用")
    for folder in (*reversed(path.parents), path):
        if create and not os.path.lexists(folder):
            folder.mkdir(exist_ok=True)
        if not stat.S_ISDIR(_check_path(folder).st_mode):
            raise ValueError("工程目录无效")
    return path


def _key(name):
    if not isinstance(name, str) or len(name) > 240:
        raise ValueError("工程相对路径无效")
    parts = name.split("/")
    if len(parts) > 16 or not all(map(_component, parts)):
        raise ValueError(f"工程相对路径无效 {name!r}")
    key = unicodedata.normalize("NFC", name).casefold()
    if key.split("/")[0] in RESERVED:
        raise ValueError(f"工程文件占用运行时保留名称 {name}")
    return key


def _snapshot(root, registered):
    """Hash and stage exactly the same bytes. Only one bounded project is held at a time."""
    data = {}
    seen = set()
    remaining = MAX_BYTES
    expected = None

    def walk(folder):
        nonlocal remaining, expected
        for path in folder.iterdir():
            info = _check_path(path)
            name = path.relative_to(root).as_posix()
            if registered and name == STAMP:
                if info.st_size != 64 or not stat.S_ISREG(info.st_mode):
                    raise ValueError("工程摘要格式有误")
                expected = path.read_text(encoding="ascii")
                continue
            key = _key(name)
            if key in seen or len(seen) >= MAX_PATHS:
                raise ValueError("工程文件名冲突或数量超限")
            seen.add(key)
            if stat.S_ISDIR(info.st_mode):
                walk(path)
                continue
            if info.st_size > remaining:
                raise ValueError("工程大小超过上限")
            with path.open("rb") as stream:
                blob = stream.read(info.st_size + 1)
            if len(blob) != info.st_size:
                raise ValueError("读取时工程内容发生变化")
            remaining -= len(blob)
            data[name] = blob

    walk(root)
    if not data.get("case.json") or len(data["case.json"]) > 65536:
        raise ValueError("需要 1–65536 字节的 case.json")
    index = [(name, hashlib.sha256(data[name]).hexdigest()) for name in sorted(data)]
    digest = hashlib.sha256(json.dumps(index).encode("ascii")).hexdigest()
    if registered and digest != expected:
        raise ValueError("工程内容与注册摘要不符，请检查后使用新 id 注册")
    return data, digest, seen


def _manifest(snapshot):
    data, digest, seen = snapshot
    try:
        m = json.loads(data["case.json"].decode("utf-8-sig"))
        json.dumps(m, allow_nan=False, ensure_ascii=False).encode("utf-8")
    except (ValueError, RecursionError) as exc:
        raise ValueError("case.json 内容无效") from exc
    if not isinstance(m, dict):
        raise ValueError("case.json 需要一个对象")
    _id(m.get("id"))
    if not isinstance(m.get("label"), str) or not m["label"].strip() or len(m["label"]) > 120:
        raise ValueError("工程名称不能为空或超过 120 个字符")
    engine, entry = m.get("engine"), m.get("entry")
    if not isinstance(engine, str) or engine not in ENGINES:
        raise ValueError("未知工程执行器")
    if not isinstance(entry, str) or entry not in data:
        raise ValueError("缺少工程入口文件")
    if engine == "matlab":
        if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{0,62}\.m", entry):
            raise ValueError("MATLAB 入口应为根目录下的标识符.m")
        for name in data:
            path = Path(name)
            if (name != entry and path.stem.casefold() == Path(entry).stem.casefold()
                    and re.fullmatch(r"\.(m|p|mex\w*|mlx|mlapp|slx|mdl)", path.suffix, re.I)):
                raise ValueError("MATLAB 工程包含可能遮蔽入口的同名程序")
    elif not entry.endswith(".py"):
        raise ValueError("需要 .py 入口")
    m.setdefault("files", {})
    if not all(isinstance(m.get(k), dict) for k in ("parameters", "metrics", "files")):
        raise ValueError("parameters、metrics、files 必须是对象")
    for options in m["files"].values():
        if not isinstance(options, list) or not options or not all(
                isinstance(name, str) and name in data for name in options):
            raise ValueError("文件选项必须是工程内已存在的文件列表")
    occupied = {_key(name) for name in data}
    for field in ("inputs", "artifacts"):
        paths = m.setdefault(field, [])
        if not isinstance(paths, list) or len(paths) > 64:
            raise ValueError(f"{field} 必须是最多 64 个文件名的列表")
        for name in paths:
            key = _key(name)
            if Path(key).suffix not in DATA_TYPES:
                raise ValueError(f"不支持的数据文件扩展名 {name}")
            if key in seen or key in occupied or any(key.startswith(k + "/") or k.startswith(key + "/") for k in occupied):
                raise ValueError(f"文件路径冲突 {name}")
            occupied.add(key)
    contracts.parameters(m, {})
    return dict(m, digest=digest)


def _write(folder, data):
    for name, blob in data.items():
        dest = folder / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("xb") as stream:
            stream.write(blob)


def _status(manifest, profiles):
    profile = profiles[manifest["engine"]]
    return dict(manifest, available=profile["available"], reason=profile["reason"])


def register(home: Path, source: Path) -> dict:
    """Local administrator operation only. Never expose this as a network tool."""
    source = _directory(source)
    target = Path(home).absolute() / "config/cases"
    if target.is_relative_to(source):
        raise ValueError("工程目录不能包含注册库")
    snapshot = _snapshot(source, False)
    manifest = _manifest(snapshot)
    root = _directory(target, create=True)
    dest = root / manifest["id"]
    if os.path.lexists(dest):
        raise FileExistsError(f"工程已存在 {manifest['id']}")
    with tempfile.TemporaryDirectory(prefix=".staging-", dir=root) as tmp:
        stage = Path(tmp) / "source"
        stage.mkdir()
        _write(stage, snapshot[0])
        (stage / STAMP).write_text(manifest["digest"], encoding="ascii")
        stage.rename(dest)
    return _status(manifest, engines.catalog(home))


def _load(home, case_id):
    root = _directory(Path(home) / "config/cases" / _id(case_id))
    snapshot = _snapshot(root, True)
    manifest = _manifest(snapshot)
    if manifest["id"] != case_id:
        raise ValueError("工程 id 与注册目录不符")
    return manifest, snapshot[0]


def catalog(home: Path) -> dict:
    """Report changed projects as unavailable, without executing any project code."""
    profiles = engines.catalog(home)
    try:
        root = _directory(Path(home) / "config/cases")
    except FileNotFoundError:
        return {}
    cases = {}
    for path in sorted(root.iterdir()):
        try:
            key = _id(path.name)
        except ValueError:
            continue
        try:
            cases[key] = _status(_load(home, key)[0], profiles)
        except (ValueError, OSError) as exc:
            cases[key] = dict(id=key, label=key, engine="", parameters={}, metrics={}, files={},
                              inputs=[], artifacts=[], digest="", available=False, reason=str(exc))
    return cases


def get(home: Path, case_id: str) -> dict:
    m = _status(_load(home, case_id)[0], engines.catalog(home))
    if not m["available"]:
        raise ValueError(m["reason"])
    return m


_PYTHON = (
    "import runpy,sys,os;"
    "sys.argv=sys.argv[1:];"
    "sys.path[:0]=[os.path.dirname(os.path.abspath(sys.argv[0])),os.getcwd()];"
    "runpy.run_path(sys.argv[0],run_name='__main__')"
)


def prepare(home: Path, folder: Path, job: dict) -> list[str]:
    """Materialize an immutable submission into a fresh cwd. Caller uses shell=False."""
    m, data = _load(home, job.get("case_id"))
    if job.get("digest") != m["digest"] or job.get("engine") != m["engine"]:
        raise ValueError("工程摘要或执行器与提交时不一致")
    profile = engines.catalog(home)[m["engine"]]
    if not profile["available"]:
        raise ValueError(profile["reason"])
    params = contracts.parameters(m, job.get("params"))
    payload = json.dumps(params, allow_nan=False).encode("ascii")
    folder = _directory(folder)
    if any(folder.iterdir()):
        raise ValueError("运行目录必须为空")
    _write(folder, data)
    _write(folder, {"input.json": payload})
    exe = profile["executable"]
    if m["engine"] == "matlab":
        # MATLAB resolves a bare name by precedence (including P-code and MEX).
        # Confirm the absolute target after startup scripts have adjusted its path.
        stem = Path(m["entry"]).stem
        expected = str(folder / m["entry"]).replace("'", "''")
        if not expected.isprintable():
            raise ValueError("MATLAB 运行路径包含控制字符")
        compare = "strcmpi" if os.name == "nt" else "strcmp"
        command = f"assert({compare}(which('{stem}'),'{expected}'),'Unexpected MATLAB entry');{stem}"
        return [exe, "-sd", str(folder), "-batch", command]
    return [exe, "-I", "-B", "-c", _PYTHON, m["entry"]]


def main():
    parser = argparse.ArgumentParser(description="在本机登记已审查的工程目录")
    parser.add_argument("command", choices=["register", "list"])
    parser.add_argument("source", type=Path, nargs="?")
    parser.add_argument("--home", type=Path, default=default_home())
    args = parser.parse_args()
    if (args.command == "register") != bool(args.source):
        parser.error("register 需要工程目录，list 不接受工程目录")
    try:
        result = register(args.home, args.source) if args.source else catalog(args.home)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
