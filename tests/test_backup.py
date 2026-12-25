import hashlib
import json
import os
import sqlite3
import stat
import subprocess
import sys
import zipfile
from contextlib import closing

import pytest

from agenthub import backup


@pytest.fixture
def paths(tmp_path):
    home = tmp_path / "home"
    for sub in ("data/engineering/job-x", "data/reports", "config", "logs", "work", ".git"):
        (home / sub).mkdir(parents=True)
    with closing(sqlite3.connect(home / backup.DB)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE sample(id INTEGER)")
    for p in ("data/engineering/job-x/solver.log", "data/reports/科研.json",
              "logs/detail", "config/agents.json", "work/code", ".git/HEAD", *backup.SKIP):
        if not p.startswith("data/hub.db"):
            (home / p).write_text(p, encoding="utf-8")
    return home, tmp_path / "snapshot.zip", tmp_path / "restored"


def test_round_trip_live_wal(paths):
    home, archive, out = paths
    with closing(sqlite3.connect(home / backup.DB)) as db:
        db.execute("INSERT INTO sample VALUES (42)")
        db.commit()
        db.execute("INSERT INTO sample VALUES (43)")
        meta = backup.create(home, archive)
        db.commit()
    assert set(meta["files"]) == {
        backup.DB, "data/engineering/job-x/solver.log", "data/reports/科研.json",
        "logs/detail", "config/agents.json"}
    assert backup.restore(archive, out) == meta
    with closing(sqlite3.connect(out / backup.DB)) as db:
        assert db.execute("SELECT id FROM sample").fetchall() == [(42,)]
    for name in set(meta["files"]) - {backup.DB}:
        assert (home / name).read_bytes() == (out / name).read_bytes()
    with pytest.raises(FileExistsError):
        backup.restore(archive, out)
    with pytest.raises(FileExistsError):
        backup.create(home, archive)
    assert (out / "logs/detail").read_text() == "logs/detail"


def test_cli(paths):
    home, archive, out = paths
    for action, args in [("create", (home, archive)), ("restore", (archive, out))]:
        r = subprocess.run([sys.executable, "-B", "-m", "agenthub.backup", action, *args],
                           capture_output=True, check=True, timeout=20)
        assert json.loads(r.stdout)["files"] == 5


def test_protect_source_and_avoid_partial_files(paths, monkeypatch):
    home, archive, out = paths
    with pytest.raises(ValueError):
        backup.create(home, home / "config/archive.zip")
    with pytest.raises(FileExistsError):
        backup.restore(home / backup.DB, home)
    monkeypatch.setattr(backup, "MAX_BYTES", 1)
    with pytest.raises(ValueError):
        backup.create(home, archive)
    assert not archive.exists()
    (home / backup.DB).write_bytes(b"broken")
    with pytest.raises(sqlite3.DatabaseError):
        backup.create(home, archive)
    assert not archive.exists()


@pytest.mark.parametrize("extra", [
    "../outside", "logs/../outside", r"logs\..\outside", "data/C:/outside", "//host/share",
    "config/data:stream", "logs/CON.txt", "logs/LPT¹.x", "logs/com2 .txt",
    "data/other.", "logs/detail ", "logs//extra", "data/HUB.DB", "data/agenthub.lock",
    "data/hub.db-wal", "data/./foo", "work/script", "logs/link", "logs/junction",
])
def test_block_unsafe_zip_member(paths, extra):
    home, archive, out = paths
    backup.create(home, archive)
    with zipfile.ZipFile(archive, "a") as z:
        item = zipfile.ZipInfo(extra)
        if extra == "logs/link":
            item.external_attr = (stat.S_IFLNK | 0o777) << 16
        if extra == "logs/junction":
            item.external_attr = stat.FILE_ATTRIBUTE_REPARSE_POINT
        z.writestr(item, b"outside")
    with pytest.raises(ValueError, match="路径|类型|禁用"):
        backup.restore(archive, out)
    assert not out.exists() and not (out.parent / "outside").exists()


def test_hardlink_rejected(paths):
    home, archive, out = paths
    try:
        os.link(home / "work/code", home / "logs/linked")
    except PermissionError:
        pytest.skip("当前沙箱不能创建测试用硬链接")
    with pytest.raises(ValueError, match="链接"):
        backup.create(home, archive)
    assert not archive.exists()


@pytest.mark.parametrize("name", ["backup.zip:secret", "COM1.zip", "backup."])
def test_block_device_and_alias_output(paths, name):
    home, archive, out = paths
    with pytest.raises(ValueError, match="路径"):
        backup.create(home, archive.parent / name)


@pytest.mark.parametrize("mode", ["missing", "tampered", "bad_db"])
def test_reject_incomplete_or_corrupt_snapshot(paths, mode):
    home, archive, out = paths
    meta = backup.create(home, archive)
    new = out.parent / "modified.zip"
    with zipfile.ZipFile(archive) as src, zipfile.ZipFile(new, "w") as dst:
        for name in meta["files"]:
            raw = src.read(name)
            if name == "logs/detail" and mode == "missing":
                continue
            if name == "logs/detail" and mode == "tampered":
                raw += b"modified"
            if name == backup.DB and mode == "bad_db":
                raw = b"invalid"
                meta["files"][name] = dict(size=len(raw), sha256=hashlib.sha256(raw).hexdigest())
            dst.writestr(name, raw)
        dst.writestr(backup.MANIFEST, json.dumps(meta))
    with pytest.raises((ValueError, sqlite3.DatabaseError)):
        backup.restore(new, out)
    assert not out.exists()
