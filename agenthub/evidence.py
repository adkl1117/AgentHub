"""Local repository identity and bounded artifact fingerprints."""

import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess


_LIMIT = 16 * 1024 * 1024
_DEVICE = re.compile(
    r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³])",
    re.IGNORECASE,
)
_OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_NOT_REPO = re.compile(
    rb"fatal: not a git repository \(or any of the parent directories\): \.git\r?\n?"
    rb"|fatal: not a git repository \(or any parent up to mount point [^\r\n]+\)\r?\n"
    rb"Stopping at filesystem boundary \(GIT_DISCOVERY_ACROSS_FILESYSTEM not set\)\.\r?\n?"
)


def _git(cwd, *args):
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith("GIT_")}
    env.update(LC_ALL="C", GIT_OPTIONAL_LOCKS="0",
               GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1",
               GIT_ALLOW_PROTOCOL="")
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        stdin=subprocess.DEVNULL, capture_output=True,
        env=env, timeout=5, check=False,
    )


def context(cwd) -> dict:
    source = Path(cwd)
    # 仅用作失败时的展示路径，不能用词法折叠后的路径做仓库定位。
    try:
        fallback = os.path.abspath(source)
    except (OSError, ValueError, RuntimeError):
        fallback = os.path.normpath(str(source)) if source.is_absolute() else os.path.abspath(os.sep)
    result = dict(root=fallback, head="", kind="unavailable",
                  workspace=fallback)
    try:
        if not stat.S_ISDIR(source.stat().st_mode):
            return result
        workspace = source.resolve(strict=True)
        result.update(root=str(workspace), workspace=str(workspace))
        top = _git(workspace, "rev-parse", "--show-toplevel")
        if top.returncode:
            if top.returncode == 128 and _NOT_REPO.fullmatch(top.stderr):
                result["kind"] = "directory"
            return result
        raw = os.fsdecode(top.stdout.rstrip(b"\r\n"))
        if not raw or not os.path.isabs(raw):
            return result
        root = Path(raw).resolve(strict=True)
        if not root.is_dir() or not workspace.is_relative_to(root):
            return result
        result["root"] = str(root)
        rev = _git(workspace, "rev-parse", "--verify", "--quiet",
                   "HEAD^{commit}")
        if rev.returncode == 0:
            oid = rev.stdout.strip().decode("ascii")
            if _OID.fullmatch(oid):
                result.update(head=oid, kind="git")
        elif rev.returncode == 1:
            ref = _git(workspace, "symbolic-ref", "--quiet", "HEAD")
            name = os.fsdecode(ref.stdout.removesuffix(b"\n"))
            if ref.returncode == 0 and name.startswith("refs/heads/"):
                found = _git(workspace, "show-ref", "--verify", "--quiet", name)
                if found.returncode == 1:
                    result["kind"] = "unborn"
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        pass
    return result


def validate_path(rel) -> str:
    if not isinstance(rel, str) or not rel:
        raise ValueError("expected a nonempty relative path")
    parts = rel.replace("\\", "/").split("/")
    for part in parts:
        stem = part.split(".", 1)[0].rstrip(" ")
        if (not part or part in (".", "..") or part.endswith((" ", "."))
                or re.search(r'[\x00-\x1f<>:"|?*]', part)
                or _DEVICE.fullmatch(stem)):
            raise ValueError("unsafe path component")
    return "/".join(parts)


def _checked_stat(path, directory=False):
    info = path.lstat()
    if (stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0)
            & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("links and reparse points are forbidden")
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(info.st_mode):
        raise ValueError("unexpected file type")
    return info


def _identity(info):
    # Windows 的路径和句柄接口可能分别报告创建时间和元数据变更时间。
    # ctime 只在同一接口内做前后核对。
    return (info.st_dev, info.st_ino, stat.S_IFMT(info.st_mode),
            info.st_size, info.st_mtime_ns)


def _snapshot(info):
    return _identity(info) + (info.st_mode, info.st_ctime_ns)


def fingerprint(cwd, rel) -> dict:
    try:
        name = validate_path(rel)
        source = Path(cwd)
        _checked_stat(source, directory=True)
        root = source.resolve(strict=True)
        parts = name.split("/")
        path = root
        for part in parts[:-1]:
            path /= part
            _checked_stat(path, directory=True)
        path /= parts[-1]
        before = _checked_stat(path)
        if not path.resolve(strict=True).is_relative_to(root):
            raise ValueError("path escapes workspace")
        if before.st_size > _LIMIT:
            raise ValueError("file exceeds 16 MiB")
        digest = hashlib.sha256()
        size = 0
        with path.open("rb") as stream:
            opened = os.fstat(stream.fileno())
            if _identity(opened) != _identity(before):
                raise ValueError("file changed before reading")
            while chunk := stream.read(1024 * 1024):
                size += len(chunk)
                if size > _LIMIT:
                    raise ValueError("file exceeds 16 MiB")
                digest.update(chunk)
            if _snapshot(os.fstat(stream.fileno())) != _snapshot(opened):
                raise ValueError("file changed during reading")
        if (size != before.st_size
                or _snapshot(_checked_stat(path)) != _snapshot(before)):
            raise ValueError("file changed during reading")
        return {"path": name, "size": size, "sha256": digest.hexdigest()}
    except (OSError, TypeError, OverflowError, RuntimeError) as exc:
        raise ValueError("cannot fingerprint artifact") from exc
