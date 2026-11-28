"""测试用的假 agent：从 stdin 读任务，按 claude -p --output-format json 的格式输出。"""
import json
import sys
import time

task = sys.stdin.read()
if "SLEEP" in task:
    time.sleep(30)
if "FAIL" in task:
    print("boom", file=sys.stderr)
    sys.exit(3)
agent_id = next((p.split("=", 1)[1] for p in task.replace("，", " ").split() if p.startswith("agent_id=")), "?")
print(json.dumps({"result": f"done by {agent_id}: {task.splitlines()[-1]}",
                  "usage": {"input_tokens": 1200, "output_tokens": 300}}))
