"""本地 git 操作：给改代码的工单建 worktree、提交、看改动、跑检查。

全部在本机完成，不 push，不碰远端。
"""
from __future__ import annotations

import subprocess
from pathlib import Path

# agent 自己的过程笔记不进提交
EXCLUDE = ":(exclude).agenthub"


class GitError(RuntimeError):
    pass


def _git(cwd: str | Path, *args: str, check: bool = True) -> str:
    try:
        p = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
    except OSError as e:
        raise GitError(f"无法运行 git：{e}") from e
    if check and p.returncode != 0:
        raise GitError((p.stderr or p.stdout).strip()[-1000:] or f"git {args[0]} 失败")
    return p.stdout


def create_worktree(repo: str | Path, trace_id: str, base: str,
                    work_dir: Path) -> tuple[str, str, str]:
    """返回 (worktree 路径, 分支名, 基准提交)。已经建过就直接返回。"""
    work_dir.mkdir(parents=True, exist_ok=True)
    path = work_dir / trace_id
    branch = f"agent/{trace_id}"
    base_commit = _git(repo, "rev-parse", base).strip()
    if not path.exists():
        _git(repo, "worktree", "add", "-q", "-b", branch, str(path), base_commit)
    return str(path), branch, base_commit


def commit_all(path: str | Path, message: str, author: str = "AgentHub") -> bool:
    """把 agent 留下的改动提交到工单分支。没有改动返回 False。"""
    _git(path, "add", "-A", "--", ".", EXCLUDE)
    if not _git(path, "diff", "--cached", "--name-only").strip():
        return False
    _git(path, "-c", f"user.name={author}", "-c", "user.email=agenthub@localhost",
         "commit", "-q", "-m", message)
    return True


def ahead(path: str | Path, base_commit: str) -> int:
    return int(_git(path, "rev-list", "--count", f"{base_commit}..HEAD").strip() or 0)


def diff(path: str | Path, base_commit: str, limit: int = 30000) -> str:
    text = _git(path, "diff", f"{base_commit}..HEAD", "--", ".", EXCLUDE)
    if len(text) > limit:
        text = text[:limit] + f"\n…（改动太长，后面省略 {len(text) - limit} 字）"
    return text


def diff_stat(path: str | Path, base_commit: str) -> str:
    lines = _git(path, "diff", "--shortstat", f"{base_commit}..HEAD").strip()
    return lines or "没有改动"


def run_checks(cwd: str | Path, cmds: list[str], timeout_s: float,
               log_path: Path) -> tuple[bool, str]:
    """依次运行检查命令，返回 (是否全部通过, 最后几十行输出)。完整输出写到 log_path。"""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    chunks: list[str] = []
    ok = True
    for cmd in cmds:
        chunks.append(f"$ {cmd}")
        try:
            p = subprocess.run(cmd, shell=True, cwd=str(cwd), capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=timeout_s)
            chunks.append((p.stdout or "") + (p.stderr or ""))
            chunks.append(f"[退出码 {p.returncode}]")
            ok = p.returncode == 0
        except subprocess.TimeoutExpired:
            chunks.append(f"[超时 {int(timeout_s)} 秒]")
            ok = False
        if not ok:
            break
    text = "\n".join(chunks)
    log_path.write_text(text, encoding="utf-8")
    tail = "\n".join(text.strip().splitlines()[-60:])
    return ok, tail
