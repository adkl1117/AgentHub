"""Local SQLite snapshots and verified restore into a fresh AgentHub home."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import stat
import tempfile
import time
import unicodedata
import zipfile
from contextlib import closing
from pathlib import Path

from . import __version__
from .instance import LOCK_NAME, PID_NAME

ROOTS = ("data", "config", "logs")
DB = "data/hub.db"
MANIFEST = "manifest.json"
SKIP = {f"data/{s}" for s in (LOCK_NAME, PID_NAME, "hub.db-wal", "hub.db-shm", "hub.db-journal")}
MAX_FILES, MAX_BYTES, MAX_META = 100_000, 32 * 1024**3, 32 * 1024**2
DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³])", re.I)


def _check_path(path: Path) -> os.stat_result:
    info = path.lstat()
    if (stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode))
            or (stat.S_ISREG(info.st_mode) and info.st_nlink > 1)):
        raise ValueError(f"不允许链接、重解析点或特殊文件 {path}")
    return info


def _path(path: Path, *, new=False) -> Path:
    path = Path(path).absolute()
    if path.anchor.startswith(("\\\\?\\", "\\\\.\\")) or any(
            not _component(p) for p in path.parts[1:]):
        raise ValueError(f"不允许的本地路径 {path}")
    for parent in reversed(path.parents):
        _check_path(parent)
    if not new:
        _check_path(path)
    elif os.path.lexists(path):
        raise FileExistsError(path)
    return path


def _component(p: str) -> bool:
    return bool(p and len(p) <= 255 and not p.endswith((" ", "."))
                and not re.search(r'[<>:"\\|?*\x00-\x1f]', p)
                and not DEVICE.fullmatch(p.split(".", 1)[0].rstrip()))


def _key(name: str) -> str:
    """Validate the portable relative path before passing it to pathlib."""
    parts = name.split("/")
    if len(parts) < 2 or parts[0] not in ROOTS or not all(map(_component, parts)):
        raise ValueError(f"备份路径不合法 {name!r}")
    return unicodedata.normalize("NFC", name).casefold()


def _files(home: Path):
    def walk(folder):
        for path in folder.iterdir():
            info = _check_path(path)
            if stat.S_ISDIR(info.st_mode):
                yield from walk(path)
            else:
                yield path.relative_to(home).as_posix(), path

    for root in ROOTS:
        directory = home / root
        if os.path.lexists(directory):
            _check_path(directory)
            yield from walk(directory)


def _integrity(db):
    db.execute("PRAGMA trusted_schema=OFF")
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("SQLite 完整性检查失败")
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone():
        raise ValueError("数据库中没有表")


def _snapshot(source: Path, target: Path):
    deadline = time.monotonic() + 120

    def progress(status, remaining, total):
        if status != sqlite3.SQLITE_DONE and time.monotonic() > deadline:
            raise TimeoutError("SQLite 备份超时")

    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src:
        with closing(sqlite3.connect(target)) as dst:
            src.backup(dst, pages=512, progress=progress)
            dst.execute("PRAGMA journal_mode=DELETE")
            _integrity(dst)


def _copy(src, dst, limit):
    sha = hashlib.sha256()
    n = 0
    while chunk := src.read(1024**2):
        n += len(chunk)
        if n > limit:
            raise ValueError("超出备份大小上限")
        sha.update(chunk)
        dst.write(chunk)
    return {"size": n, "sha256": sha.hexdigest()}


def create(home: Path, archive: Path) -> dict:
    """Use SQLite's online backup API. Other files should be quiescent."""
    home, archive = _path(home), _path(archive, new=True)
    if any(archive.is_relative_to(home / root) for root in ROOTS):
        raise ValueError("备份文件不能放在备份范围内")
    files, seen = {}, set()
    for name, path in _files(home):
        key = _key(name)
        if key in SKIP:
            continue
        if key in seen or len(files) >= MAX_FILES:
            raise ValueError("文件重名或数量过多")
        files[name] = path
        seen.add(key)
    if DB not in files:
        raise ValueError("缺少 data/hub.db")
    meta = {"format": 1, "version": __version__, "created_at": time.time(), "files": {}}
    with tempfile.TemporaryDirectory(dir=archive.parent) as tmp:
        snapshot = Path(tmp) / "hub.db"
        _snapshot(files[DB], snapshot)
        files[DB] = snapshot
        # Exclusive creation also guards against a second simultaneous backup.
        with os.fdopen(os.open(archive, os.O_CREAT | os.O_EXCL | os.O_WRONLY |
                               getattr(os, "O_BINARY", 0), 0o600), "wb") as stream:
            try:
                with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as z:
                    remaining = MAX_BYTES
                    for name, path in files.items():
                        _check_path(path)
                        with path.open("rb") as src, z.open(name, "w", force_zip64=True) as dst:
                            entry = _copy(src, dst, remaining)
                        remaining -= entry["size"]
                        meta["files"][name] = entry
                    raw = json.dumps(meta, ensure_ascii=False).encode("utf-8")
                    if len(raw) > MAX_META:
                        raise ValueError("备份清单过大")
                    z.writestr(MANIFEST, raw)
                stream.flush()
                os.fsync(stream.fileno())
            except BaseException:
                stream.close()
                archive.unlink()
                raise
    return meta


def _inventory(z):
    seen, names, size = set(), [], 0
    for item in z.infolist():
        name = item.filename
        mode = stat.S_IFMT(item.external_attr >> 16)
        if (name != item.orig_filename or mode not in (0, stat.S_IFREG)
                or item.external_attr & (stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_DIRECTORY)
                or item.flag_bits & 1 or item.compress_type not in (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED)):
            raise ValueError("不支持此备份文件类型")
        key = name if name == MANIFEST else _key(name)
        if key in seen or key in SKIP:
            raise ValueError(f"重复或禁用的文件 {name!r}")
        seen.add(key)
        if name == MANIFEST:
            if item.file_size > MAX_META:
                raise ValueError("备份清单过大")
            continue
        names.append(name)
        size += item.file_size
        if size > MAX_BYTES or len(names) > MAX_FILES:
            raise ValueError("备份超过上限")
    if MANIFEST not in seen or DB not in names:
        raise ValueError("缺少备份清单或数据库")
    meta = json.loads(z.read(MANIFEST))
    if (not isinstance(meta, dict) or meta.get("format") != 1
            or not isinstance(meta.get("files"), dict) or set(meta["files"]) != set(names)):
        raise ValueError("备份清单不匹配")
    return meta


def restore(archive: Path, new_home: Path) -> dict:
    """Validate every file in an isolated sibling, never overwrite a home."""
    archive, new_home = _path(archive), _path(new_home, new=True)
    with zipfile.ZipFile(archive) as z, tempfile.TemporaryDirectory(dir=new_home.parent) as tmp:
        meta = _inventory(z)
        stage = Path(tmp) / "home"
        stage.mkdir(mode=0o700)
        for name, entry in meta["files"].items():
            target = stage / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(name) as src, target.open("xb") as dst:
                actual = _copy(src, dst, z.getinfo(name).file_size)
            if actual != entry:
                raise ValueError(f"文件校验失败 {name}")
        with closing(sqlite3.connect((stage / DB).as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            _integrity(db)
        _path(new_home, new=True)
        stage.rename(new_home)
    return meta


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="action", required=True)
    save = sub.add_parser("create")
    save.add_argument("home", type=Path)
    save.add_argument("archive", type=Path)
    load = sub.add_parser("restore")
    load.add_argument("archive", type=Path)
    load.add_argument("new_home", type=Path)
    args = cli.parse_args()
    try:
        if args.action == "create":
            meta = create(args.home, args.archive)
        else:
            meta = restore(args.archive, args.new_home)
    except (OSError, ValueError, sqlite3.Error, zipfile.BadZipFile) as exc:
        cli.error(str(exc))
    print(json.dumps({"action": args.action, "files": len(meta["files"]),
                      "version": meta.get("version"), "created_at": meta.get("created_at")}))


if __name__ == "__main__":
    main()
