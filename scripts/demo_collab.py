"""跨 agent 协作演示：让几个不同的 agent 分工做一个原创小游戏「星港快递」。

做的事：
1. 把 demo/star-courier 的初始代码复制到本机一个新的 git 仓库（默认 D:\\AgentHub\\demo\\star-courier）。
2. 在 D:\\AgentHub\\config\\rules.json（本机规则）里加上这个项目和一条「build」规则。AgentHub 会自动重新加载规则。
3. 按模块提交 4 张工单，每张指定一个处理人：引擎 Claude、界面和美术 Codex、关卡 Codex·DeepSeek。
   每张单子在自己的分支里写代码 → 跑检查 → 换另一个 agent 审查 → 自动合并 → 合并后复检。
4. 4 张都完成后，再提交一张「整合与打磨」工单给 Claude。
5. 一直打印进度，直到全部结束。随时可以在 http://127.0.0.1:8765/#flow 看工作串。

用法（在 AgentHub 代码目录里）：
    .venv\\Scripts\\python scripts\\demo_collab.py
    .venv\\Scripts\\python scripts\\demo_collab.py --assign levels=codex   # 没配 DeepSeek 时改派
    .venv\\Scripts\\python scripts\\demo_collab.py --no-wait                # 只提交，不等结果
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
from agenthub.config import Settings  # noqa: E402

SEED = REPO_ROOT / "demo" / "star-courier"
PROJECT = "star-courier"

MODULES = [
    ("engine", "claude", "引擎：操控、碰撞、状态机", "js/engine.js",
     "按 CONTRACT.md 的 Engine 部分重写 js/engine.js：飞船惯性和最高速度、出屏幕从另一边出现、"
     "一次只能带一个包裹、靠近自动拾取和投递、撞小行星扣命并短暂无敌、超时失败、剩余时间转成过关奖励，"
     "完整的 title→playing→clear→…→win/over 状态机，空格继续或重开。保留 Game.start / step / state 三个接口。"),
    ("art", "codex", "美术：飞船、小行星、空间站、包裹、星空", "js/art.js",
     "按 CONTRACT.md 的 Art 部分重写 js/art.js：全部用 canvas 矢量绘制（不用图片），"
     "多层视差星空、带喷焰的飞船、由 seed 决定的不规则小行星、会发光旋转的空间站、会轻微浮动的包裹。风格统一、深色太空配色。"),
    ("ui", "codex", "界面：HUD 和各个画面", "js/ui.js",
     "按 CONTRACT.md 的 UI 部分重写 js/ui.js：清晰的 HUD（关卡、分数、倒计时、生命、当前货物颜色、送达进度），"
     "标题画面（游戏名、操作说明）、过关、失败、通关画面，中文文字，和深色太空风格协调。"),
    ("levels", "codex-deepseek", "关卡：5 关难度递增", "js/levels.js",
     "按 CONTRACT.md 的 Levels 部分重写 js/levels.js：至少 5 关，难度递增（站点和包裹更多、小行星更多更快、时间更紧），"
     "每关起一个有趣的中文名字；遵守坐标范围和不重叠的要求，出生点离小行星至少 120 像素。"),
]
FINAL = ("polish", "claude", "整合与打磨", "",
         "四个模块都已经合并。通读 index.html 和 js/ 下的四个文件，修好模块之间不一致的地方（字段名、颜色、坐标、文字），"
         "实际想一想玩起来的手感并做小幅调整，让游戏从标题到通关完整可玩。只做必要的修改。")


def http(base: str, path: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", "X-AgentHub": "1"},
                                 method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return json.loads(e.read().decode() or "{}")


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def setup_repo(path: Path) -> None:
    if (path / ".git").exists():
        print(f"仓库已存在，直接使用：{path}")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(SEED, path, dirs_exist_ok=True)
    git(path, "init", "-q", "-b", "main")
    git(path, "add", "-A")
    git(path, "-c", "user.name=AgentHub", "-c", "user.email=agenthub@localhost",
        "commit", "-q", "-m", "星港快递：初始骨架和模块接口")
    print(f"已建好演示仓库：{path}")


def setup_rules(s: Settings, path: Path) -> Path:
    target = s.home / "config" / "rules.json"
    src = target if target.exists() else REPO_ROOT / "config" / "rules.json"
    cfg = json.loads(src.read_text(encoding="utf-8"))
    if target.exists():
        shutil.copy2(target, target.with_suffix(".json.bak"))
    cfg.setdefault("projects", {})[PROJECT] = {
        "path": str(path), "base": "main", "play": "index.html",
        "checks": [f'"{sys.executable}" checks/check_game.py'],
    }
    rule = {"id": "collab-build", "_说明": "跨 agent 协作演示：按指定处理人直接写代码，检查和换人审查通过后自动合并。",
            "match": {"kind": ["build"], "project": [PROJECT]}, "skill": "", "tier": "code",
            "start_stage": "code", "mode": "auto_merge", "priority": 2,
            "max_retries": 2, "max_fix_rounds": 2, "max_runs": 10, "timeout_min": 25, "token_budget": 0}
    cfg["rules"] = [rule] + [r for r in cfg.get("rules", []) if r.get("id") != "collab-build"]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已写入本机规则：{target}")
    return target


def submit(base: str, key: str, who: str, title: str, file: str, task: str) -> str:
    body = (f"{task}\n\n目标文件：{file}\n先读 README.md 和 CONTRACT.md。只改这个文件。" if file else task)
    r = http(base, "/api/events", {"source": "manual", "kind": "build", "project": PROJECT, "title": title,
                                   "body": body, "assignee": who, "fingerprint": f"demo:{key}:{int(time.time())}"})
    if "error" in r:
        sys.exit(f"提交「{title}」失败：{r['error']}")
    print(f"  已提交 {r['trace_id']}  {title}  → {who}")
    return r["trace_id"]


def wait(base: str, ids: list[str], every: float) -> dict[str, dict]:
    last, told = "", set()
    while True:
        rows = {t["trace_id"]: t for t in http(base, "/api/flows").get("tickets", []) if t["trace_id"] in ids}
        line = "  " + " | ".join(f"{rows[i]['title'][:8]}:{rows[i]['status']}/{rows[i]['stage']}" for i in ids if i in rows)
        if line != last:
            print(time.strftime("%H:%M:%S"), line)
            last = line
        if all(rows.get(i, {}).get("status") in ("done", "closed", "failed") for i in ids):
            return rows
        for i in ids:
            if rows.get(i, {}).get("status") == "need_human" and i not in told:
                told.add(i)
                print(f"  「{rows[i]['title']}」在等你决定：{rows[i]['reason']}\n  请到 {base}/#decide 处理，脚本会继续等。")
        time.sleep(every)


def main() -> None:
    s = Settings()
    ap = argparse.ArgumentParser(description="跨 agent 协作演示：星港快递")
    ap.add_argument("--url", default=f"http://127.0.0.1:{s.port}")
    ap.add_argument("--path", default=str(s.home / "demo" / PROJECT), help="演示仓库放在哪")
    ap.add_argument("--assign", action="append", default=[], help="改派，例如 levels=codex")
    ap.add_argument("--no-wait", action="store_true")
    ap.add_argument("--every", type=float, default=15)
    a = ap.parse_args()

    state = http(a.url, "/api/state")
    if "agents" not in state:
        sys.exit(f"连不上 AgentHub（{a.url}），请先启动服务。")
    over = dict(x.split("=", 1) for x in a.assign)
    path = Path(a.path)
    setup_repo(path)
    setup_rules(s, path)
    for _ in range(30):
        if PROJECT in http(a.url, "/api/state").get("projects", []):
            break
        time.sleep(1)
    else:
        sys.exit("AgentHub 没有加载到新规则。请确认服务的数据目录是 " + str(s.home))

    print("提交 4 个模块的工单：")
    ids = [submit(a.url, k, over.get(k, who), t, f, task) for k, who, t, f, task in MODULES]
    if a.no_wait:
        print("已提交。到 http://127.0.0.1:8765/#flow 看进度。")
        return
    rows = wait(a.url, ids, a.every)
    if not all(r["status"] == "done" for r in rows.values()):
        print("有模块没有完成（结案或失败），先不做整合。详情见工作串。")
    else:
        k, who, t, f, task = FINAL
        fid = submit(a.url, k, over.get(k, who), t, f, task)
        wait(a.url, [fid], a.every)
    print(f"\n完成。游戏：{a.url}/play/{PROJECT}/index.html  （或侧边栏「演示项目」）\n仓库：{path}")


if __name__ == "__main__":
    main()
