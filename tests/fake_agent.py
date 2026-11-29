"""测试用的假 agent：从 stdin 读任务，按 claude -p --output-format json 的格式输出。

收到自动化工单（[AgentHub 工单]）时，按阶段模拟真实 agent：
- triage：任务里有 WANT_CODE 回 need_code，有 TRIAGE_FAIL 就失败退出，否则 ok
- code：在当前目录写 out.txt；任务里有 BAD_FIRST 时先写 bad（让检查失败）
- fix：把 out.txt 改成 good
- review：标题里有 REVIEW_CHANGES 回 changes，否则 pass
"""
import json
import re
import sys
import time
from pathlib import Path

task = sys.stdin.read()
if "SLEEP" in task:
    time.sleep(30)
agent_id = next((p.split("=", 1)[1] for p in task.replace("，", " ").split() if p.startswith("agent_id=")), "?")


def reply(text):
    print(json.dumps({"result": text, "usage": {"input_tokens": 1200, "output_tokens": 300}}))
    sys.exit(0)


if "[AgentHub 工单]" in task:
    stage = re.search(r"阶段=(\w+)", task).group(1)
    if stage == "triage":
        if "TRIAGE_FAIL" in task:
            print("boom", file=sys.stderr)
            sys.exit(3)
        reply("要改 out.txt\nOUTCOME: need_code" if "WANT_CODE" in task else "不是问题，已答复\nOUTCOME: ok")
    if stage == "code":
        target = re.search(r"目标文件：(\S+)", task)
        if target:   # 跨 agent 演示：在分到的模块文件末尾加一行，模拟改代码
            with open(target.group(1), "a", encoding="utf-8") as f:
                f.write(f"\n// {agent_id} 完成了这个模块\n")
            reply("模块写好了\nOUTCOME: ok")
        Path("out.txt").write_text("bad" if "BAD_FIRST" in task else "good", encoding="utf-8")
        Path(".agenthub/notes").mkdir(parents=True, exist_ok=True)
        Path(f".agenthub/notes/{agent_id}.md").write_text("笔记", encoding="utf-8")
        reply("写了 out.txt\nOUTCOME: ok")
    if stage == "fix":
        Path("out.txt").write_text("good", encoding="utf-8")
        reply("按意见改好了\nOUTCOME: ok")
    if stage == "review":
        reply("有问题\nVERDICT: changes" if "REVIEW_CHANGES" in task else "没有问题\nVERDICT: pass")

if "FAIL" in task:
    print("boom", file=sys.stderr)
    sys.exit(3)
print(json.dumps({"result": f"done by {agent_id}: {task.splitlines()[-1]}",
                  "usage": {"input_tokens": 1200, "output_tokens": 300}}))
