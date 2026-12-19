"""启动子 agent 的命令行（无头模式）并拿回结果。

每个平台怎么调用写在 config/agents.json 里，命令参数不对时改那个文件即可，不用动代码。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from queue import Queue, Empty
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path


@dataclass
class RunResult:
    status: str      # done | failed | timeout
    output: str      # 子 agent 的最终回复（给调用方看）
    stderr: str = ""
    tokens: int | None = None  # CLI 上报的用量（单轮或会话累计），拿不到时为 None
    session_id: str | None = None  # 会话 id（spec 配了 session_from 才解析），续跑用
    model: str | None = None       # 输出里报告的实际模型（spec 配了 model_from 才解析）
    effort: str | None = None      # CLI 或会话记录报告的实际思考强度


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


def validate_team(team: list[dict]) -> str:
    if not isinstance(team, list) or not 1 <= len(team) <= 6:
        return "team 需要 1~6 个角色"
    names = set()
    for role in team:
        if not isinstance(role, dict) or role.keys() - {"name", "responsibility", "instructions", "model", "effort"}:
            return "team 角色格式错误或含未知字段"
        if not all(isinstance(v, str) for v in role.values()):
            return "team 角色字段必须是字符串"
        name = role.get("name", "")
        if not re.fullmatch("[a-z][a-z0-9_]{0,31}", name) or name in {"default", "worker", "explorer"}:
            return "team 角色 name 不合法或是保留名"
        if name in names:
            return "team 角色 name 重复"
        names.add(name)
        resp = role.get("responsibility", "")
        if not resp.strip() or len(resp) > 200 or len(role.get("instructions", "")) > 4000:
            return "team 需要 responsibility（1~200 字），instructions 最多 4000 字"
        for key in ("model", "effort"):
            if key in role and not re.fullmatch("[A-Za-z0-9._-]{1,80}", role[key]):
                return f"team 的 {key} 不合法"
    return ""


def write_roles(folder: Path, team: list[dict]) -> list[dict]:
    folder.mkdir(parents=True, exist_ok=True)
    files = []
    for role in team:
        name, resp = role["name"], role["responsibility"]
        path = folder.resolve() / f"{name}.toml"
        instructions = "\n".join([resp, role.get("instructions", ""),
                                  "只做自己的职责，不再派子 agent，不要调用 hub_*，最终回复只写结论和文件路径。"])
        values = dict(name=name, description=resp, developer_instructions=instructions)
        if "model" in role:
            values["model"] = role["model"]
        if "effort" in role:
            values["model_reasoning_effort"] = role["effort"]
        # JSON 双引号转义兼容 TOML，另需处理 DEL。
        content = "".join(f"{k} = {json.dumps(v, ensure_ascii=False)}\n" for k, v in values.items())
        path.write_text(content.replace("\x7f", "\\u007f"), encoding="utf-8")
        files.append({"name": name, "file": path.as_posix()})
    return files


def build_command(spec: dict, prompt: str, write: bool, outfile: str,
                  resume_session_id: str | None = None, model: str = "", effort: str = "",
                  team: list[dict] | None = None) -> tuple[list[str], str | None]:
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
    if team:
        cfg = spec["team"]
        eargs.extend(a.format(n=len(team)) for a in cfg["args"])
        for role in team:
            eargs.extend(a.format(name=role["name"], file=role["file"]) for a in cfg["role_args"])
    else:
        eargs.extend(spec.get("solo_args", []))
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
        pattern = mode.split(":", 1)[1]
        header = re.search(pattern, stderr or "")
        if header:
            return header.group(1)
        m = re.findall(pattern, stdout or "")
        if m:
            last = m[-1]
            return last if isinstance(last, str) else last[0]
    return None


def _reported_regex(pattern: str, stdout: str, stderr: str) -> str | None:
    try:
        match = re.search(pattern, f"{stdout}\n{stderr}")
    except re.error:
        return None
    if match:
        return ((match.group(1) if match.groups() else match.group(0)) or "").strip() or None
    return None


def parse_model(spec: dict, stdout: str, stderr: str) -> str | None:
    """按 spec["model_from"] 取实际使用的模型：json:<点路径> | json-keys:<字段>（取该对象的键名）| regex:<正则>。"""
    mode = spec.get("model_from") or ""
    if mode.startswith("regex:"):
        return _reported_regex(mode.split(":", 1)[1], stdout, stderr)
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


def parse_effort(spec: dict, stdout: str, stderr: str, session_id: str | None = None) -> str | None:
    """从 CLI 输出或 Claude 会话取思考强度。"""
    mode = spec.get("effort_from") or ""
    if mode.startswith("regex:"):
        return _reported_regex(mode.split(":", 1)[1], stdout, stderr)
    if mode != "claude-session" or not session_id or not re.fullmatch(r"[0-9a-fA-F-]+", session_id):
        return None
    config_dir = (spec.get("env") or {}).get("CLAUDE_CONFIG_DIR", os.environ.get("CLAUDE_CONFIG_DIR"))
    try:
        projects = Path(config_dir or "~/.claude").expanduser() / "projects"
        for path in projects.glob(f"*/{session_id}.jsonl"):
            effort = None
            try:
                with path.open("rb") as session:
                    for line in session:
                        try:
                            entry = json.loads(line.decode("utf-8"))
                        except (ValueError, RecursionError):
                            continue
                        if isinstance(entry, dict) and entry.get("type") == "assistant":
                            value = entry.get("effort")
                            if isinstance(value, str):
                                effort = value.strip() or None
            except OSError:
                continue
            if effort:
                return effort
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def antigravity_model(conv_id: str | None, root: Path | None = None) -> str | None:
    """从 Antigravity 本机对话库取实际模型（桥接只知道 flash 这类档位）。库结构不是公开接口，读不到就返回 None。"""
    if not conv_id or not re.fullmatch(r"[0-9a-fA-F-]+", conv_id):
        return None
    path = (root or Path.home() / ".gemini" / "antigravity" / "conversations") / f"{conv_id}.db"
    seen: Counter[str] = Counter()
    try:
        if not path.is_file():
            return None
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=2)) as db:
            for row in db.execute("SELECT * FROM gen_metadata"):
                names = {n.decode() for v in row if isinstance(v, (bytes, str))
                         for n in re.findall(rb"gemini-[a-z0-9.\-]+", v if isinstance(v, bytes) else v.encode("utf-8"))}
                if len(names) == 1:   # 一行里有多个名字的是模型目录，不代表用了哪个
                    seen.update(names)
    except (sqlite3.Error, OSError, ValueError):
        return None
    return seen.most_common(1)[0][0] if seen else None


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
        result = subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
        if result.returncode == 0 or proc.poll() is not None:
            return
        # 受限环境下 taskkill 可能无法枚举进程，仍可用已有句柄结束直接子进程。
    if proc.poll() is None:
        proc.kill()


def _event(line) -> dict:
    try:
        data = json.loads(line)
        return data if isinstance(data, dict) else {}
    except (ValueError, RecursionError):
        return {}


def _codex_tokens(usage, *, rollout=False) -> int | None:
    """与 codex exec 的 tokens used 一致，扣除缓存命中的输入。"""
    if not isinstance(usage, dict):
        return None
    total = usage.get("total_tokens")
    if not rollout:
        parts = [usage.get(k) for k in ("input_tokens", "output_tokens")]
        counts = [n for n in parts if isinstance(n, int)]
        if counts:
            total = sum(counts)
    if not isinstance(total, int):
        return None
    cached = usage.get("cached_input_tokens")
    return max(0, total - (cached if isinstance(cached, int) else 0))


class Rollout:
    """只读新增的完整行。子会话会带上父历史，身份只认第一条元数据。"""

    def __init__(self, home: Path, tid: str):
        self.home, self.tid = home, tid
        self.path = None
        self.offset = 0
        self.history_start = None
        self.info = {}

    def read(self, final=False) -> dict:
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", self.tid):
            return {}
        try:
            if not self.path:
                self.path = next(self.home.glob(f"*/*/*/rollout-*-{self.tid}.jsonl"), None)
            if self.path:
                with self.path.open("rb") as f:
                    f.seek(self.offset)
                    for line in f:
                        if not final and not line.endswith(b"\n"):
                            break
                        self.consume(_event(line))
                        self.offset += len(line)
        except OSError:
            pass
        return self.info.copy()

    def consume(self, entry):
        kind, data = entry.get("type"), entry.get("payload")
        if not isinstance(data, dict):
            return
        if kind == "session_meta" and not self.offset:
            self.info["name"] = data.get("agent_role") or ""
            try:
                self.history_start = int(data.get("subagent_history_start_ordinal"))
            except (TypeError, ValueError, OverflowError):
                pass
        if self.history_start is not None:
            try:
                if int(entry.get("ordinal")) < self.history_start:
                    return
            except (TypeError, ValueError, OverflowError):
                return
        if kind == "turn_context":
            self.info.update(model=data.get("model"), effort=data.get("effort"))
        elif kind == "event_msg":
            event = data.get("type")
            if event == "token_count":
                info = data.get("info")
                usage = info.get("total_token_usage") if isinstance(info, dict) else None
                tokens = _codex_tokens(usage, rollout=True)
                if tokens is not None:
                    self.info["tokens"] = tokens
            elif event == "task_complete":
                self.info.update(status="done", summary=data.get("last_agent_message") or "")
            elif event in ("turn_aborted", "task_failed", "turn_failed", "error"):
                self.info.update(status="failed", summary=str(data.get("message") or event))
            elif event == "task_started":
                self.info.update(status="working", summary="")


def _stream_team(proc, prompt, timeout, home, resume, on_event, known):
    """三个管道独立读写。即使组长静默等待，也定时查看子线程的 rollout。"""
    lines = Queue(maxsize=256)
    deadline = time.monotonic() + timeout
    children = {tid: Rollout(home, tid) for tid in known}
    seen = {}
    sid, message, usage, model, effort = resume, "", None, None, None

    def feed():
        try:
            with proc.stdin:
                proc.stdin.write(prompt)
        except (BrokenPipeError, OSError):
            pass

    def collect():
        try:
            with proc.stdout:
                for line in proc.stdout:
                    lines.put(line)
        finally:
            lines.put(None)

    def refresh(final=False):
        for tid, log in children.items():
            info = log.read(final)
            if seen.get(tid) != info:
                if on_event:
                    on_event(tid, info)
                seen[tid] = info

    timed_out = False
    next_check = 0
    with ThreadPoolExecutor(3) as pool:
        stderr = pool.submit(proc.stderr.read)
        pool.submit(feed)
        reader = pool.submit(collect)
        try:
            while True:
                now = time.monotonic()
                if now >= deadline and not timed_out and proc.poll() is None:
                    timed_out = True
                    _kill_tree(proc)
                if now >= next_check:
                    refresh()
                    next_check = now + .5
                try:
                    line = lines.get(timeout=.1)
                except Empty:
                    continue
                if line is None:
                    break
                event = _event(line)
                kind = event.get("type")
                if kind == "thread.started" and isinstance(event.get("thread_id"), str):
                    sid = event.get("thread_id") or sid
                if kind in ("thread.started", "turn.started", "turn.completed", "turn_context"):
                    model = event.get("model") or model
                    effort = event.get("effort") or event.get("reasoning_effort") or effort
                if kind == "turn.completed":
                    usage = _codex_tokens(event.get("usage"))
                item = event.get("item")
                if kind != "item.completed" or not isinstance(item, dict):
                    continue
                if item.get("type") == "agent_message":
                    message = item.get("text") or ""
                if item.get("type") == "collab_tool_call" and item.get("tool") == "spawn_agent":
                    for tid in item.get("receiver_thread_ids") or []:
                        if isinstance(tid, str) and tid and tid not in children:
                            children[tid] = Rollout(home, tid)
                    refresh()
            try:
                proc.wait(timeout=max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                timed_out = True
                _kill_tree(proc)
                proc.wait()
            reader.result()
            refresh(final=True)
        except BaseException:
            if proc.poll() is None:
                _kill_tree(proc)
            # 消费者异常时也要放行阻塞在有界队列上的读线程。
            while not reader.done():
                try:
                    lines.get(timeout=.1)
                except Empty:
                    pass
            raise
    main = Rollout(home, sid).read(final=True) if sid else {}
    status = "timeout" if timed_out else ("failed" if proc.returncode else "done")
    return RunResult(status, message, stderr.result(), main.get("tokens", usage), sid,
                     main.get("model") or model, main.get("effort") or effort)


def run_agent(spec: dict, prompt: str, cwd: str, write: bool, timeout_s: float,
              env_extra: dict[str, str] | None = None,
              resume_session_id: str | None = None, model: str = "", effort: str = "",
              team: list[dict] | None = None, on_event=None, known_threads=()) -> RunResult:
    fd, outfile = tempfile.mkstemp(prefix="agenthub-", suffix=".txt")
    os.close(fd)
    try:
        cmd, stdin_text = build_command(spec, prompt, write, outfile, resume_session_id,
                                      model, effort, team)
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
        if team:
            home = Path(env.get("CODEX_HOME") or "~/.codex").expanduser() / "sessions"
            res = _stream_team(proc, stdin_text, timeout_s, home, resume_session_id, on_event, known_threads)
            res.output = parse_output({"parse": "file"}, res.output, outfile)
            if res.status == "failed" and not res.output:
                res.output = res.stderr.strip()[-2000:]
            return res
        try:
            stdout, stderr = proc.communicate(stdin_text, timeout=timeout_s)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            stdout, stderr = proc.communicate()
            status = "timeout"
        else:
            status = "failed" if proc.returncode else "done"
        stdout, stderr = stdout or "", stderr or ""
        output = parse_output(spec, stdout, outfile)
        if status == "failed" and not output:
            output = stderr.strip()[-2000:]
        sid = parse_session(spec, stdout, stderr)
        return RunResult(status, output, stderr, parse_tokens(stdout, stderr), sid,
                         parse_model(spec, stdout, stderr),
                         parse_effort(spec, stdout, stderr, sid or resume_session_id))
    finally:
        if (env_extra or {}).get("AGENTHUB_AGENT_ID"):
            PROCS.pop(env_extra["AGENTHUB_AGENT_ID"], None)
        try:
            os.remove(outfile)
        except OSError:
            pass
