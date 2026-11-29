"""本地 git 操作：给改代码的工单建 worktree、提交、看改动、跑检查、合并、发布。

全部在本机完成。只有 push() 会碰远端，而它只在你在控制台点「推送到云端」时才会被调用。
"""
from __future__ import annotations

import re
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


# ---------------------------------------------------------------- 第 3、4 期：合并、复检、发布、推送
def _ensure_on_clean_base(repo: str | Path, base: str) -> None:
    cur = _git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
    if cur != base:
        raise GitError(f"仓库当前在 {cur} 分支，请先切回 {base} 再合并")
    if _git(repo, "status", "--porcelain", "--untracked-files=no").strip():
        raise GitError("仓库里有没提交的改动，请先提交或暂存（git stash）再合并")


def merge(repo: str | Path, branch: str, base: str, message: str) -> str:
    """把工单分支 --no-ff 合进本地 base 分支，返回合并提交。有冲突就放弃合并并报错。"""
    _ensure_on_clean_base(repo, base)
    p = subprocess.run(["git", "-c", "user.name=AgentHub", "-c", "user.email=agenthub@localhost",
                        "merge", "--no-ff", "-m", message, branch], cwd=str(repo),
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode != 0:
        _git(repo, "merge", "--abort", check=False)
        raise GitError("合并冲突，已放弃这次合并：" + (p.stdout + p.stderr).strip()[-500:])
    return _git(repo, "rev-parse", "HEAD").strip()


def revert_merge(repo: str | Path, merge_commit: str, base: str) -> str:
    """撤销一次合并（git revert -m 1），返回新的提交。"""
    _ensure_on_clean_base(repo, base)
    _git(repo, "-c", "user.name=AgentHub", "-c", "user.email=agenthub@localhost",
         "revert", "--no-edit", "-m", "1", merge_commit)
    return _git(repo, "rev-parse", "HEAD").strip()


def remove_worktree(repo: str | Path, path: str | Path) -> None:
    _git(repo, "worktree", "remove", "--force", str(path), check=False)
    _git(repo, "worktree", "prune", check=False)


def delete_branch(repo: str | Path, branch: str) -> None:
    _git(repo, "branch", "-d", branch, check=False)


def verify_commit(repo: str | Path, commit: str, cmds: list[str], timeout_s: float,
                  work_dir: Path, name: str, log_path: Path) -> tuple[bool, str]:
    """在一个临时的 detached worktree 里对指定提交跑检查，跑完删掉，不碰你的工作目录。"""
    path = work_dir / name
    remove_worktree(repo, path)
    work_dir.mkdir(parents=True, exist_ok=True)
    _git(repo, "worktree", "add", "-q", "--detach", str(path), commit)
    try:
        return run_checks(path, cmds, timeout_s, log_path)
    finally:
        remove_worktree(repo, path)


_VER = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")


def next_version(repo: str | Path) -> str:
    tags = _git(repo, "tag", "--list", "v*").split()
    vers = sorted(tuple(int(x) for x in m.groups()) for m in map(_VER.match, tags) if m)
    if not vers:
        return "v0.1.0"
    a, b, c = vers[-1]
    return f"v{a}.{b}.{c + 1}"


def tag_release(repo: str | Path, tag: str, ref: str, notes: str) -> str:
    if not re.match(r"^\w[\w.\-/]*$", tag):
        raise GitError(f"tag 名不合法：{tag}")
    _git(repo, "-c", "user.name=AgentHub", "-c", "user.email=agenthub@localhost",
         "tag", "-a", tag, "-m", notes, ref)
    return _git(repo, "rev-parse", f"{tag}^{{commit}}").strip()


def push(repo: str | Path, base: str, timeout_s: float = 180) -> str:
    """把本地 base 分支和 tag 推到 origin。只在你点「推送到云端」时调用。"""
    try:
        p = subprocess.run(["git", "push", "origin", base, "--follow-tags"], cwd=str(repo),
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout_s)
    except subprocess.TimeoutExpired as e:
        raise GitError(f"推送超时（{int(timeout_s)} 秒）") from e
    if p.returncode != 0:
        raise GitError((p.stderr or p.stdout).strip()[-800:] or "推送失败")
    return (p.stderr or p.stdout).strip()[-500:]
