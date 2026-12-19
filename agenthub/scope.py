"""受保护目录的只读快照。仅比较大小与修改时间，不能判断修改者。"""
from __future__ import annotations

import json
import math
import os
import stat
import time
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import NamedTuple


def _key(path):
    return os.path.normcase(os.path.normpath(path))


def _paths(name, values):
    if not isinstance(values, list) or (name == "watch" and not values):
        raise ValueError(f"{name} 必须是路径列表，watch 不能为空")
    paths = {}
    for value in values:
        if not isinstance(value, str) or not value.strip() or "\0" in value:
            raise ValueError(f"{name} 路径必须为非空字符串")
        path = PureWindowsPath(value)
        if path.anchor or ".." in path.parts or any(
            ":" in p or p.endswith((" ", ".")) for p in path.parts
        ):
            raise ValueError(f"{name} 必须是 root 内的相对路径: {value}")
        if name == "watch" and any(_key(p) == ".git" for p in path.parts):
            raise ValueError(f"watch 不允许检查 .git: {value}")
        paths.setdefault(_key(path.as_posix()), path.as_posix())
    return list(paths.values())


@dataclass
class Scope:
    root: Path
    watch: list[str]
    prune: list[str] = field(default_factory=list)
    max_entries: int = 20000
    max_seconds: float = 2.0

    def __post_init__(self):
        if not isinstance(self.root, (str, Path)) or "\0" in str(self.root) or not Path(self.root).is_absolute():
            raise ValueError("root 必须是绝对路径")
        self.root = Path(os.path.normpath(self.root))
        self.watch = _paths("watch", self.watch)
        self.prune = _paths("prune", self.prune)
        if type(self.max_entries) is not int or self.max_entries <= 0:
            raise ValueError("max_entries 必须是正整数")
        if type(self.max_seconds) not in (int, float) or not 0 < self.max_seconds < math.inf:
            raise ValueError("max_seconds 必须是有限正数")

    def matches(self, cwd):
        return _key(os.path.abspath(cwd)) == _key(self.root)


def load(path: Path) -> Scope | None:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise ValueError(f"无法读取 {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("配置必须是 JSON 对象")
    try:
        return Scope(**{k: v for k, v in data.items() if not k.startswith("_")})
    except TypeError as exc:
        raise ValueError(f"配置字段错误: {exc}") from exc


@dataclass
class Snapshot:
    files: dict[str, tuple[int, int]] = field(default_factory=dict)
    dirs: dict[str, bool] = field(default_factory=dict)
    elapsed: float = 0.0
    errors: list[str] = field(default_factory=list)
    owners: dict[str, str] = field(default_factory=dict)

    @property
    def dirs_done(self):
        return sum(self.dirs.values())

    @property
    def dirs_total(self):
        return len(self.dirs)

    @property
    def complete(self):
        return not self.errors and self.dirs_done == self.dirs_total


class _Limit(Exception):
    pass


def _directory_link(info):
    attrs = getattr(info, "st_file_attributes", 0)
    if os.name == "nt":
        return attrs & stat.FILE_ATTRIBUTE_DIRECTORY and attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT
    # POSIX 链接不标明目标类型，禁止跟随后只能保守处理。
    return stat.S_ISLNK(info.st_mode)


def snapshot(scope: Scope) -> Snapshot:
    start = time.perf_counter()
    result = Snapshot(dirs=dict.fromkeys(scope.watch, False))
    skip = {_key(p) for p in scope.watch + scope.prune}
    count = 0

    def check_time():
        if time.perf_counter() - start > scope.max_seconds:
            raise _Limit(f"超过 max_seconds={scope.max_seconds}")

    def watch_path(watch):
        # 独立入口也要逐级检查，否则可能通过被排除的父目录进入连接点。
        path = scope.root
        for parent in (*reversed(path.parents), path):
            if _directory_link(os.stat(parent, follow_symlinks=False)):
                raise OSError(f"目录连接点或符号链接: {parent}")
        for part in Path(watch).parts:
            check_time()
            if os.name == "nt":
                # 取得磁盘实际大小写，不用会解析链接的 resolve。
                with os.scandir(path) as entries:
                    for entry in entries:
                        check_time()
                        if _key(entry.name) == _key(part):
                            part = entry.name
                            break
                    else:
                        raise FileNotFoundError(str(path / part))
            path /= part
            if _directory_link(os.stat(path, follow_symlinks=False)):
                raise OSError(f"目录连接点或符号链接: {path}")
        return path

    def fail(reason):
        nonlocal ok
        ok = False
        if len(result.errors) < 10:
            result.errors.append(f"{watch}: {reason}")

    for watch in scope.watch:
        ok = True
        try:
            check_time()
            base = watch_path(watch).relative_to(scope.root).as_posix()
            pending = ["" if base == "." else base + "/"]
            owner = _key(watch)
            while pending:
                prefix = pending.pop()
                directory = scope.root / prefix
                check_time()
                try:
                    if _directory_link(os.stat(directory, follow_symlinks=False)):
                        fail(f"目录连接点或符号链接: {directory}")
                        continue
                    with os.scandir(directory) as entries:
                        for entry in entries:
                            check_time()
                            count += 1
                            if count > scope.max_entries:
                                raise _Limit(f"超过 max_entries={scope.max_entries}")
                            if _key(entry.name) == ".git":
                                continue
                            rel = prefix + entry.name
                            if _key(rel) in skip:
                                continue
                            try:
                                info = entry.stat(follow_symlinks=False)
                            except FileNotFoundError:
                                continue
                            except OSError as exc:
                                fail(f"{rel}: {exc}")
                                continue
                            if _directory_link(info):
                                fail(f"目录连接点或符号链接: {rel}")
                            elif stat.S_ISDIR(info.st_mode):
                                pending.append(rel + "/")
                            elif stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
                                result.files[rel] = (info.st_size, info.st_mtime_ns)
                                result.owners[rel] = owner
                except OSError as exc:
                    fail(f"{directory}: {exc}")
            check_time()
            result.dirs[watch] = ok
        except _Limit as exc:
            fail(exc)
            break
        except OSError as exc:
            fail(exc)
    result.elapsed = time.perf_counter() - start
    return result


class Diff(NamedTuple):
    added: list[str]
    modified: list[str]
    deleted: list[str]


def diff(before: Snapshot, after: Snapshot) -> Diff:
    def finished(snap):
        return {_key(p) for p, ok in snap.dirs.items() if ok}

    both = finished(before) & finished(after)
    old = {_key(p): p for p in before.files}
    new = {_key(p): p for p in after.files}
    return Diff(
        sorted(new[k] for k in new.keys() - old.keys() if after.owners[new[k]] in both),
        sorted(new[k] for k in new.keys() & old.keys() if before.files[old[k]] != after.files[new[k]]),
        sorted(old[k] for k in old.keys() - new.keys() if before.owners[old[k]] in both),
    )
