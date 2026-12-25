import hashlib
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from agenthub import evidence


def test_context_git(tmp_path, monkeypatch):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args], text=True).strip()
    git("init", "-q")
    sub = tmp_path / "sub"
    sub.mkdir()
    assert evidence.context(sub)["kind"] == "unborn"
    git("-c", "user.name=Test", "-c", "user.email=t@example.org", "commit", "--allow-empty", "-qm", "base")
    head = git("rev-parse", "HEAD")
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "not-the-git-dir"))
    assert evidence.context(sub) == dict(root=str(tmp_path.resolve()), head=head,
                                         kind="git", workspace=str(sub.resolve()))


@pytest.mark.parametrize("message,kind", [
    (b"fatal: not a git repository (or any of the parent directories): .git\n", "directory"),
    (b"fatal: not a git repository (or any parent up to mount point /mnt/work)\n"
     b"Stopping at filesystem boundary (GIT_DISCOVERY_ACROSS_FILESYSTEM not set).\n", "directory"),
    (b"fatal: not a git repository: /gone/.git\n", "unavailable"),
])
def test_plain_and_mount(tmp_path, monkeypatch, message, kind):
    monkeypatch.setattr(evidence, "_git", lambda *a: SimpleNamespace(returncode=128, stderr=message))
    assert evidence.context(tmp_path)["kind"] == kind


def test_fallback(tmp_path, monkeypatch):
    bad = tmp_path / "missing" / ".." / "unknown"
    assert evidence.context(bad)["workspace"] == os.path.abspath(bad)
    monkeypatch.chdir(tmp_path)
    def loop(*a, **k):
        raise RuntimeError("link loop")
    monkeypatch.setattr(Path, "resolve", loop)
    result = evidence.context(".")
    assert result == dict(root=os.getcwd(), head="", kind="unavailable", workspace=os.getcwd())


@pytest.mark.parametrize("path", ["..", "../outside", "/out", "D:out", "x:secret", "a//b",
                                  "a/b.", "a/NUL.txt", "a\\COM1", "x/.", ""])
def test_bad_path(path):
    with pytest.raises(ValueError):
        evidence.validate_path(path)


def test_fingerprint(tmp_path):
    (tmp_path / "out").mkdir()
    file = tmp_path / "out" / "demo.bat"
    file.write_bytes(b"abc")
    assert evidence.fingerprint(tmp_path, "out\\demo.bat") == {
        "path": "out/demo.bat", "size": 3, "sha256": hashlib.sha256(b"abc").hexdigest()}
    with file.open("wb") as stream:
        stream.truncate(16 * 1024 * 1024 + 1)
    with pytest.raises(ValueError):
        evidence.fingerprint(tmp_path, "out/demo.bat")
    with pytest.raises(ValueError):
        evidence.fingerprint(tmp_path, "out")


def test_windows_ctime_is_not_cross_checked(tmp_path, monkeypatch):
    file = tmp_path / "receipt.md"
    file.write_text("test")
    original = os.fstat
    def handle_stat(fd):
        st = original(fd)
        return SimpleNamespace(st_mode=st.st_mode, st_ino=st.st_ino, st_dev=st.st_dev,
                               st_size=st.st_size, st_mtime_ns=st.st_mtime_ns, st_ctime_ns=st.st_ctime_ns+1)
    monkeypatch.setattr(os, "fstat", handle_stat)
    assert evidence.fingerprint(tmp_path, file.name)["size"] == 4
