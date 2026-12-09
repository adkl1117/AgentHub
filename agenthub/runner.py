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
    session_id: str | None = None  # 会话 id（spec 配了 session_from 才解析），续跑用
    model: str | None = None       # 输出里报告的实际模型（spec 配了 model_from 才解析）


def _resolve(exe: str) -> str:
    """Windows 上 npm 装的命令是 .cmd，需要 which 找到完整路径。"""
    found = shutil.which(exe)
    return found or exe


def can_resume(spec: dict) -> bool:
    """平台配了怎么取会话 id 和怎么恢复，才支持续跑。"""
    return bool(spec.get("session_from") and (spec.get("resume") or spec.get("resume_cmd")))


def utf8_env() -> dict[str, str]:
    """让子进程（python、PowerShell 里的脚本等）尽量按 UTF-8 读写，避免中文变成 ?。"""
    env = {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    if sys.platform != "win32":
        env.update({"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"})
    return env


def _expand(base: list[str], name: str, args: list[str]) -> tuple[list[str], bool]:
    if name in base:
        i = base.index(name)
        return base[:i] + args + base[i + 1:], True
    return base, False


def build_command(spec: dict, prompt: str, write: bool, outfile: str,
                  resume_session_id: str | None = None, model: str = "", effort: str = "") -> tuple[list[str], str | None]:
    base = list(spec["cmd"])
    if resume_session_id and can_resume(spec):
        # resume_cmd 是完整命令模板（子命令位置不同时用）；resume 是接在 cmd 后面的参数
        base = list(spec["resume_cmd"]) if spec.get("resume_cmd") else base + list(spec["resume"])
    else:
        resume_session_id = None
    # model_args/effort_args 里的 {model}/{effort} 会被替换；模板里有 {model_args}/{effort_args}
    # 就插在那里，否则接在 cmd 后面（resume 时同样生效）
    margs = [a.replace("{model}", model) for a in spec.get("model_args", [])] if model else []
    eargs = [a.replace("{effort}", effort) for a in spec.get("effort_args", [])] if effort else []
    base, has_m = _expand(base, "{model_args}", margs)
    base, has_e = _expand(base, "{effort_args}", eargs)
    base = base + ([] if has_m else margs) + ([] if has_e else eargs)
    mode_args = list(spec.get("write_args" if write else "readonly_args", []))
    if "{mode_args}" in base:   # 模板里用 {mode_args} 指定只读/可写参数插在哪（codex 要放在 resume 之前）
        i = base.index("{mode_args}")
        base = base[:i] + mode_args + base[i + 1:]
        mode_args = []
    cmd = base + mode_args + list(spec.get("tail", []))
    subst = {"{outfile}": outfile, "{session_id}": resume_session_id or ""}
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


def parse_session(spec: dict, stdout: str, stderr: str) -> str | None:
    """按 spec["session_from"] 取会话 id：json:<字段> 或 regex:<正则，第 1 组是 id>。"""
    mode = spec.get("session_from") or ""
    if mode.startswith("json:"):
        key = mode.split(":", 1)[1]
        text = (stdout or "").strip()
        for cand in (text, text.splitlines()[-1] if text else ""):
            try:
                data = json.loads(cand)
            except (json.JSONDecodeError, ValueError):
                continue
            if isinstance(data, dict) and data.get(key):
                return str(data[key])
    elif mode.startswith("regex:"):
        m = re.findall(mode.split(":", 1)[1], f"{stdout}\n{stderr}")
        if m:
            last = m[-1]
            return last if isinstance(last, str) else last[0]
    return None


def parse_model(spec: dict, stdout: str, stderr: str) -> str | None:
    """按 spec["model_from"] 取实际使用的模型：json:<点路径> | json-keys:<字段>（取该对象的键名）| regex:<正则>。"""
    mode = spec.get("model_from") or ""
    if mode.startswith("regex:"):
        m = re.search(mode.split(":", 1)[1], f"{stdout}\n{stderr}")
        return (m.group(1) if m.groups() else m.group(0)).strip() if m else None
    if mode.startswith(("json:", "json-keys:")):
        kind, path = mode.split(":", 1)
        text = (stdout or "").strip()
        for cand in (text, text.splitlines()[-1] if text else ""):
            try:
                data = json.loads(cand)
            except (json.JSONDecodeError, ValueError):
                continue
            for k in path.split("."):
                data = data.get(k) if isinstance(data, dict) else None
            if kind == "json-keys" and isinstance(data, dict) and data:
                return ", ".join(map(str, data))
            if kind == "json" and isinstance(data, (str, int, float)) and str(data):
                return str(data)
    return None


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


# 正在跑的子进程，按 AGENTHUB_AGENT_ID 登记，供 hub_cancel 杀掉
PROCS: dict[str, subprocess.Popen] = {}


def _kill_tree(proc: subprocess.Popen) -> None:
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
    else:
        proc.kill()


def run_agent(spec: dict, prompt: str, cwd: str, write: bool, timeout_s: float,
              env_extra: dict[str, str] | None = None,
              resume_session_id: str | None = None, model: str = "", effort: str = "") -> RunResult:
    fd, outfile = tempfile.mkstemp(prefix="agenthub-", suffix=".txt")
    os.close(fd)
    try:
        cmd, stdin_text = build_command(spec, prompt, write, outfile, resume_session_id,
                                      model, effort)
        env = {**os.environ, **utf8_env(), **(spec.get("env") or {}), **(env_extra or {})}
        try:
            proc = subprocess.Popen(
                cmd, cwd=cwd, env=env, text=True, encoding="utf-8", errors="replace",
                stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
        except OSError as e:
            return RunResult("failed", f"无法启动 {cmd[0]}：{e}")
        key = (env_extra or {}).get("AGENTHUB_AGENT_ID")
        if key:
            PROCS[key] = proc
        try:
            stdout, stderr = proc.communicate(stdin_text, timeout=timeout_s)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            stdout, stderr = proc.communicate()
            return RunResult("timeout", parse_output(spec, stdout or "", outfile), stderr or "",
                             parse_tokens(stdout or "", stderr or ""),
                             parse_session(spec, stdout or "", stderr or ""),
                             parse_model(spec, stdout or "", stderr or ""))
        text = parse_output(spec, stdout or "", outfile)
        tokens = parse_tokens(stdout or "", stderr or "")
        sid = parse_session(spec, stdout or "", stderr or "")
        used = parse_model(spec, stdout or "", stderr or "")
        if proc.returncode != 0:
            return RunResult("failed", text or (stderr or "").strip()[-2000:], stderr or "", tokens, sid, used)
        return RunResult("done", text, stderr or "", tokens, sid, used)
    finally:
        if (env_extra or {}).get("AGENTHUB_AGENT_ID"):
            PROCS.pop(env_extra["AGENTHUB_AGENT_ID"], None)
        try:
            os.remove(outfile)
        except OSError:
            pass
