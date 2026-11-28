"""启动子 agent 的命令行（无头模式）并拿回结果。

每个平台怎么调用写在 config/agents.json 里，命令参数不对时改那个文件即可，不用动代码。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass
class RunResult:
    status: str      # done | failed | timeout
    output: str      # 子 agent 的最终回复（给调用方看）
    stderr: str = ""
    tokens: int | None = None  # 本次消耗的 token；拿不到时为 None


def _resolve(exe: str) -> str:
    """Windows 上 npm 装的命令是 .cmd，需要 which 找到完整路径。"""
    found = shutil.which(exe)
    return found or exe


def build_command(spec: dict, prompt: str, write: bool, outfile: str) -> tuple[list[str], str | None]:
    cmd = (list(spec["cmd"]) + list(spec.get("write_args" if write else "readonly_args", []))
           + list(spec.get("tail", [])))
    subst = {"{outfile}": outfile}
    via_stdin = spec.get("prompt_via", "stdin") == "stdin"
    if not via_stdin:
        subst["{prompt}"] = prompt
    out = []
    for part in cmd:
        for k, v in subst.items():
            part = part.replace(k, v)
        out.append(part)
    if not via_stdin and "{prompt}" not in " ".join(cmd):
        out.append(prompt)
    out[0] = _resolve(out[0])
    return out, (prompt if via_stdin else None)


def parse_output(spec: dict, stdout: str, outfile: str) -> str:
    mode = spec.get("parse", "text")
    if mode == "file":
        try:
            text = Path(outfile).read_text(encoding="utf-8").strip()
            if text:
                return text
        except OSError:
            pass
        return stdout.strip()
    if mode.startswith("json:"):
        key = mode.split(":", 1)[1]
        for candidate in (stdout.strip(), stdout.strip().splitlines()[-1] if stdout.strip() else ""):
            try:
                data = json.loads(candidate)
                if isinstance(data, dict) and key in data:
                    return str(data[key])
            except (json.JSONDecodeError, IndexError):
                continue
        return stdout.strip()
    return stdout.strip()


_USAGE_KEYS = ("input_tokens", "output_tokens", "cache_creation_input_tokens",
               "cache_read_input_tokens", "prompt_tokens", "completion_tokens")


def _sum_usage(u) -> int | None:
    if not isinstance(u, dict):
        return None
    if isinstance(u.get("total_tokens"), (int, float)):
        return int(u["total_tokens"])
    vals = [u[k] for k in _USAGE_KEYS if isinstance(u.get(k), (int, float))]
    return int(sum(vals)) if vals else None


def parse_tokens(stdout: str, stderr: str) -> int | None:
    """尽量从输出里找 token 用量。
    - claude -p --output-format json：顶层 usage（官方格式）
    - agy -p --output-format json：顶层 usage（官方文档有此字段，内部键名为猜测）
    - codex exec：结尾打印 "tokens used: N"（猜测）
    """
    text = (stdout or "").strip()
    for cand in (text, text.splitlines()[-1] if text else ""):
        try:
            data = json.loads(cand)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(data, dict):
            n = _sum_usage(data.get("usage"))
            if n is not None:
                return n
    m = re.findall(r"tokens used[:\s]*([\d,]+)", f"{stdout}\n{stderr}", re.IGNORECASE)
    if m:
        return int(m[-1].replace(",", ""))
    return None


def _kill_tree(proc: subprocess.Popen) -> None:
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
    else:
        proc.kill()


def run_agent(spec: dict, prompt: str, cwd: str, write: bool, timeout_s: float,
              env_extra: dict[str, str] | None = None) -> RunResult:
    fd, outfile = tempfile.mkstemp(prefix="agenthub-", suffix=".txt")
    os.close(fd)
    try:
        cmd, stdin_text = build_command(spec, prompt, write, outfile)
        env = {**os.environ, **(spec.get("env") or {}), **(env_extra or {})}
        try:
            proc = subprocess.Popen(
                cmd, cwd=cwd, env=env, text=True, encoding="utf-8", errors="replace",
                stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
        except OSError as e:
            return RunResult("failed", f"无法启动 {cmd[0]}：{e}")
        try:
            stdout, stderr = proc.communicate(stdin_text, timeout=timeout_s)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            stdout, stderr = proc.communicate()
            return RunResult("timeout", parse_output(spec, stdout or "", outfile), stderr or "",
                             parse_tokens(stdout or "", stderr or ""))
        text = parse_output(spec, stdout or "", outfile)
        tokens = parse_tokens(stdout or "", stderr or "")
        if proc.returncode != 0:
            return RunResult("failed", text or (stderr or "").strip()[-2000:], stderr or "", tokens)
        return RunResult("done", text, stderr or "", tokens)
    finally:
        try:
            os.remove(outfile)
        except OSError:
            pass
