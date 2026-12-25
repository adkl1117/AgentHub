"""Static conversion and trusted, isolated registration of wizard output."""

import io
import json
from pathlib import Path
import shutil
import subprocess
import zipfile

import pytest

from agenthub import casebook
from test_research_examples import execute


HTML = (Path(__file__).resolve().parents[1] / "agenthub/web/importer.html").read_text(encoding="utf-8")
JS = HTML.split("<script>\n", 1)[1].split("const byId=", 1)[0]


def run_js(script):
    if not shutil.which("node"):
        pytest.skip("Node.js is required for wizard checks")
    code = "const I18N={lang:'en'},assert=require('node:assert/strict');\n" + JS + script
    proc = subprocess.run(["node", "-"], input=code.encode(), capture_output=True, timeout=15)
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")
    return proc.stdout


def unpack_demo(folder, engine):
    binary = run_js("""
const engine=%s,spec=parseSource(examples[engine],engine);
const fields=spec.params.map(p=>({...p,unit:"mm"}));
const metrics=spec.outs.map(key=>({key,unit:key==="area"?"mm²":"mm"}));
const files=buildFiles(spec,"rectangle_"+engine,"矩形",fields,metrics);
zip(files).arrayBuffer().then(buffer=>process.stdout.write(Buffer.from(buffer)));
""" % json.dumps(engine))
    with zipfile.ZipFile(io.BytesIO(binary)) as archive:
        assert archive.testzip() is None
        assert set(archive.namelist()) == (
            {"case.json", "ah_entry.py", "ah_source.py"} if engine == "python"
            else {"case.json", "ah_entry.m", "rectangle_stats.m"})
        archive.extractall(folder)


@pytest.mark.parametrize("engine", ["python", "matlab"])
def test_wizard_package(tmp_path, engine):
    unpack_demo(tmp_path / "source", engine)
    case = casebook.register(tmp_path, tmp_path / "source")
    assert case["engine"] == engine and case["label"] == "矩形"
    assert case["parameters"]["width"]["default"] == 4
    assert case["parameters"]["height"]["default"] == 7
    assert case["metrics"] == {"area": {"unit": "mm²"}, "perimeter": {"unit": "mm"}}
    if engine == "python":
        result, _ = execute(tmp_path, case, {"height": 9})
        assert result["metrics"] == {"area": 36, "perimeter": 26}


def test_parse_and_overrides():
    run_js(r"""
const py=parseSource("def example(x: int, y: float=-1.5e-2) -> float: return max(x,y)", "python");
assert.equal(py.params[0].type,"integer");
assert.equal(py.params[0].value,"");
assert.equal(py.params[1].value,"-1.5e-2");
assert.deepEqual(py.outs,["value"]);
const fields=py.params.map(p=>({...p,unit:"mm",value:p.value||"2"}));
const metrics=[{key:"largest",unit:"mm"}];
const files=buildFiles(py,"my_case","My case",fields,metrics);
assert.equal(JSON.parse(files["case.json"]).metrics.largest.unit,"mm");
assert.equal(files["ah_source.py"],py.source);
for(const id of ["bad-id/../x","COM1","con","a\n\n","a;echo",""])assert.throws(()=>buildFiles(py,id,"My case",fields,metrics));
assert.throws(()=>buildFiles(py,"my_case","My case",fields,[{key:"alert()",unit:"mm"}]));
for(const value of ["","1.5","3e500","2.00000000000000001","1e-500","9007199254740992","0xff","null"]){
  fields[0].value=value;
  assert.throws(()=>buildFiles(py,"my_case","My case",fields,metrics));
}
const m=parseSource("% example\nfunction speed = velocity(dx,dt)\nspeed=dx/dt;\nend", "matlab");
assert.deepEqual(m.outs,["speed"]);
assert.equal(m.params[1].value,"");
assert.deepEqual(parseSource("def rect(x,y): return (x + y), (x * y)", "python").outs,["value1","value2"]);
assert.deepEqual(parseSource("def rect(x,y): return (x, y)", "python").outs,["x","y"]);
assert.deepEqual(parseSource("def rect(x,y): return(x,y)", "python").outs,["x","y"]);
assert.deepEqual(parseSource("def rect(x,y): return (((x, y)))", "python").outs,["x","y"]);
""")


def test_no_execution_or_remote_source():
    assert "innerHTML" not in HTML
    assert "connect-src 'none'" in HTML
    assert "fetch(" not in HTML and "XMLHttpRequest" not in HTML
    run_js(r"""
for(const text of ["x=1", "def f(x=None): return x","def f(*args): return 1",
                   "def f(y): return [y]", "def f(x): return {'y':x}", "def f(x): pass", "def f(x): return (",
                   "def f(constructor): return 0","def f(x,x): return 1", "def f(x=side_effect()): return x"]){
  assert.throws(()=>parseSource(text,"python"));
}
for(const text of ["x=1;", "function y = ../x(a)", "function y = NUL(a)", "function y = ah_entry(x)",
                   "function y = bad(varargin)", "function [a,a] = dup(x)"]){
  assert.throws(()=>parseSource(text,"matlab"));
}
const source="throw new Error('do not run me')\ndef f(x=2): return x";
assert.equal(parseSource(source,"python").source,source);
""")
