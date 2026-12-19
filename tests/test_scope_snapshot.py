import json
import os
import subprocess
import stat
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from agenthub import scope
from agenthub.config import REPO_ROOT, Settings


def test_scope_example():
    assert scope.load(REPO_ROOT / "config/scope.example.json") is not None


@pytest.mark.skipif(not os.getenv("AGENTHUB_TEST_SCOPE"), reason="需显式指定 AGENTHUB_TEST_SCOPE")
def test_real_folder_readonly():
    config = scope.load(Path(os.environ["AGENTHUB_TEST_SCOPE"]))
    assert config is not None
    for i in range(5):
        start = time.perf_counter()
        before = scope.snapshot(config)
        after = scope.snapshot(config)
        changes = scope.diff(before, after)
        elapsed = time.perf_counter() - start
        print(f"组 {i+1} 合计 {elapsed:.3f}s 变化 {sum(map(len, changes))}")
        for snap in (before, after):
            print(f"{snap.dirs_done}/{snap.dirs_total} 文件 {len(snap.files)} "
                  f"{snap.elapsed:.3f}s 完整 {snap.complete} 异常 {snap.errors}")
        for snap in (before, after):
            assert snap.complete and snap.dirs_done == snap.dirs_total == len(config.watch)
            assert snap.elapsed <= 2
        assert elapsed <= 4


def put(path, data="x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data, encoding="utf-8")
    return path


def test_load(tmp_path):
    path = Settings(home=tmp_path).scope_file
    assert path == tmp_path / "config/scope.json"
    assert scope.load(path) is None
    put(path, "{")
    with pytest.raises(ValueError, match="scope.json"):
        scope.load(path)
    put(path, json.dumps(dict(root=str(tmp_path), watch=["a/b", r"a\b", "./a/b/"], _note=1)))
    cfg = scope.load(path)
    assert cfg.watch == ["a/b"] and cfg.prune == []
    assert (cfg.max_entries, cfg.max_seconds) == (20000, 2.0)
    assert cfg.matches(tmp_path / "sub/..")
    assert not cfg.matches(tmp_path / "sub")
    assert not cfg.matches(tmp_path.parent)


@pytest.mark.parametrize("bad", [
    [], {}, {"root": 1}, {"root": "abc"}, {"root": None}, {"watch": []},
    {"watch": "x"}, {"watch": [""]}, {"watch": [1]}, {"watch": ["../outside"]},
    {"watch": [r"a\..\..\x"]}, {"watch": ["/abc"]}, {"watch": ["D:rel"]},
    {"watch": [r"D:\abs"]}, {"watch": ["a/.git/sub"]}, {"prune": ["../x"]},
    {"prune": None}, {"wrong": True}, {"max_entries": 0}, {"max_entries": 1.5},
    {"max_entries": True}, {"max_seconds": False}, {"max_seconds": -1},
    {"max_seconds": "2"}, {"max_seconds": float("inf")}, {"max_seconds": float("nan")},
])
def test_bad_config(tmp_path, bad):
    data = {"root": str(tmp_path), "watch": ["x"]} | bad if bad else bad
    with pytest.raises(ValueError, match="."):
        scope.load(put(tmp_path / "config.json", json.dumps(data)))


def test_changes(tmp_path):
    cfg = scope.Scope(tmp_path, ["源码 A", "备份", "源码 A/runtime/nested", "源码 A/sub"],
                      ["源码 A/runtime"])
    for name in ["源码 A/.git/HEAD", "备份/.git", "源码 A/runtime/other/x", "outside/x"]:
        put(tmp_path / name)
    names = ["源码 A/f", "备份/f", "源码 A/runtime/nested/f", "源码 A/sub/f"]
    for name in names:
        put(tmp_path / name, "已有改动")
    before = scope.snapshot(cfg)
    assert before.complete and set(before.files) == set(names)
    assert before.owners[names[3]] == os.path.normcase("源码 A/sub")
    put(tmp_path / names[0], "再次修改!")
    (tmp_path / names[1]).unlink()
    stamp = before.files[names[2]][1] + 2_000_000_000
    os.utime(tmp_path / names[2], ns=(stamp, stamp))
    put(tmp_path / "备份/z")
    put(tmp_path / "备份/a")
    after = scope.snapshot(cfg)
    assert after.complete
    assert scope.diff(before, after) == (["备份/a", "备份/z"], [names[0], names[2]], ["备份/f"])


@pytest.mark.skipif(os.name != "nt", reason="Windows 路径")
def test_case(tmp_path):
    file = put(tmp_path / "App/Lib/File")
    put(tmp_path / "App/Lib/.GIT")
    put(tmp_path / "App/Lib/Skip/x")
    cfg = scope.Scope(tmp_path, ["app/lib", r"App\Lib"], ["app/lib/skip", r"APP\LIB\SKIP"])
    assert len(cfg.watch) == len(cfg.prune) == 1
    assert cfg.matches(tmp_path.as_posix().upper())
    before = scope.snapshot(cfg)
    assert list(before.files) == ["App/Lib/File"]
    file.rename(file.with_name("FILE"))
    put(file.with_name("FILE"), "changed")
    assert scope.diff(before, scope.snapshot(cfg)) == ([], ["App/Lib/FILE"], [])


def test_partial(tmp_path, monkeypatch):
    cfg = scope.Scope(tmp_path, ["a", "a/sub", "b"])
    for name in ["a/change", "a/lost/f", "a/sub/f", "b/f"]:
        put(tmp_path / name)
    before = scope.snapshot(cfg)
    put(tmp_path / "a/change", "changed")
    put(tmp_path / "a/new")
    (tmp_path / "a/sub/f").unlink()
    put(tmp_path / "b/new")
    real = os.scandir

    def denied(path):
        if path == tmp_path / "a/lost":
            raise PermissionError("denied")
        return real(path)

    monkeypatch.setattr(os, "scandir", denied)
    after = scope.snapshot(cfg)
    assert not after.complete and "denied" in after.errors[0]
    assert after.dirs == {"a": False, "a/sub": True, "b": True}
    assert scope.diff(before, after) == (["b/new"], ["a/change"], ["a/sub/f"])
    assert scope.diff(after, before) == (["a/sub/f"], ["a/change"], ["b/new"])


def test_missing(tmp_path):
    put(tmp_path / "ok/f")
    snap = scope.snapshot(scope.Scope(tmp_path, [str(i) for i in range(20)] + ["ok"]))
    assert not snap.complete and snap.dirs_done == 1 and len(snap.errors) == 10
    assert "ok/f" in snap.files


def test_limits(tmp_path, monkeypatch):
    put(tmp_path / "a/sub/f")
    put(tmp_path / "b/f")
    cfg = scope.Scope(tmp_path, ["a", "b"], max_entries=2)
    snap = scope.snapshot(cfg)
    assert snap.dirs == {"a": True, "b": False} and "max_entries" in snap.errors[0]
    cfg.max_entries = 3
    assert scope.snapshot(cfg).complete
    real = os.scandir
    now = [0]

    def slow(path):
        if path in (tmp_path / "a", tmp_path / "b"):
            now[0] += 1.1
        return real(path)

    monkeypatch.setattr(scope.time, "perf_counter", lambda: now[0])
    monkeypatch.setattr(os, "scandir", slow)
    snap = scope.snapshot(cfg)
    assert snap.dirs == {"a": True, "b": False} and "max_seconds" in snap.errors[0]


def test_disappearing_file(tmp_path, monkeypatch):
    put(tmp_path / "a/f")
    real = os.DirEntry.stat

    def gone(entry, **kwargs):
        if entry.name == "f":
            raise FileNotFoundError
        return real(entry, **kwargs)

    monkeypatch.setattr(os.DirEntry, "stat", gone)
    snap = scope.snapshot(scope.Scope(tmp_path, ["a"]))
    assert snap.complete and not snap.files


def test_junction(tmp_path):
    put(tmp_path / "target/sub/f")
    put(tmp_path / "ok/f")
    link = tmp_path / "a/link"
    link.parent.mkdir()
    if os.name == "nt":
        run = subprocess.run(["cmd", "/c", "mklink", "/J", link, tmp_path / "target"], capture_output=True)
        if run.returncode:
            pytest.skip(f"mklink /J 失败 {run.stdout} {run.stderr}")
    else:
        link.symlink_to(tmp_path / "target", target_is_directory=True)
    snap = scope.snapshot(scope.Scope(tmp_path, ["a", "a/link/sub", "ok"]))
    assert snap.dirs == {"a": False, "a/link/sub": False, "ok": True}
    assert len(snap.errors) == 2 and list(snap.files) == ["ok/f"]


@pytest.mark.skipif(os.name != "nt", reason="Windows 链接类型")
def test_link_metadata(tmp_path, monkeypatch):
    put(tmp_path / "a/file")
    put(tmp_path / "a/dir")

    def metadata(entry, *, follow_symlinks):
        assert not follow_symlinks
        attrs = stat.FILE_ATTRIBUTE_REPARSE_POINT
        if entry.name == "dir":
            attrs |= stat.FILE_ATTRIBUTE_DIRECTORY
        return SimpleNamespace(st_file_attributes=attrs, st_mode=stat.S_IFLNK,
                               st_size=12, st_mtime_ns=34)

    monkeypatch.setattr(os.DirEntry, "stat", metadata)
    snap = scope.snapshot(scope.Scope(tmp_path, ["a"]))
    assert snap.files == {"a/file": (12, 34)}
    assert not snap.complete and "a/dir" in snap.errors[0]


@pytest.mark.skipif(os.name != "nt", reason="Windows 链接类型")
@pytest.mark.parametrize("directory", [True, False])
def test_symlink(tmp_path, directory):
    target = put(tmp_path / "target/f")
    link = tmp_path / "a/link"
    link.parent.mkdir()
    try:
        link.symlink_to(target.parent if directory else target, target_is_directory=directory)
    except OSError as exc:
        pytest.skip(str(exc))
    snap = scope.snapshot(scope.Scope(tmp_path, ["a"]))
    if directory:
        assert not snap.complete and snap.errors and not snap.files
    else:
        info = link.lstat()
        assert snap.complete and snap.files == {"a/link": (info.st_size, info.st_mtime_ns)}
