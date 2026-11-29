"""星港快递的完整检查：静态检查四个模块的接口；装了 Node 时再用 checks/smoke.js 真跑几百帧。"""
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NEED = {
    "js/art.js": ["window.Art", "drawBackground", "drawShip", "drawAsteroid", "drawStation", "drawParcel"],
    "js/levels.js": ["window.LEVELS"],
    "js/ui.js": ["window.UI", "drawHUD", "drawScreen"],
    "js/engine.js": ["window.Game", "start", "step", "state"],
}
BANNED = [r"\bimport\s", r"\bexport\s", r"https?://", r"\bfetch\("]

errors = []
for rel, words in NEED.items():
    f = ROOT / rel
    if not f.is_file():
        errors.append(f"缺少 {rel}")
        continue
    text = f.read_text(encoding="utf-8")
    for w in words:
        if w not in text:
            errors.append(f"{rel} 里找不到 {w}")
    for pat in BANNED:
        if re.search(pat, text):
            errors.append(f"{rel} 用了不允许的写法：{pat}（不能用模块语法或网络资源）")
if errors:
    print("\n".join("FAIL: " + e for e in errors))
    sys.exit(1)

node = shutil.which("node")
if not node:
    print("OK（静态检查通过；没有找到 Node，跳过运行测试）")
    sys.exit(0)
p = subprocess.run([node, str(ROOT / "checks" / "smoke.js")], capture_output=True, text=True,
                   encoding="utf-8", errors="replace", timeout=120)
print((p.stdout + p.stderr).strip())
sys.exit(p.returncode)
