"""控制台页面的脚本至少要能被解析：一个语法错误会让整页不渲染、视图切换失效。"""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parent.parent / "agenthub" / "web"


@pytest.mark.skipif(not shutil.which("node"), reason="没装 Node.js，跳过前端语法检查")
@pytest.mark.parametrize("page", sorted(p.name for p in WEB.glob("*.html")))
def test_page_scripts_parse(page, tmp_path):
    html = (WEB / page).read_text(encoding="utf-8")
    for i, js in enumerate(re.findall(r"<script>(.*?)</script>", html, re.S)):
        f = tmp_path / f"{page}.{i}.js"
        f.write_text(js, encoding="utf-8")
        r = subprocess.run(["node", "--check", str(f)], capture_output=True, text=True)
        assert r.returncode == 0, f"{page} 第 {i + 1} 段脚本有语法错误：\n{r.stderr}"
