import json
import subprocess
import sys

import pytest

from agenthub import casebook


@pytest.fixture
def source(tmp_path):
    root = tmp_path / "source 试验"
    root.mkdir()
    (root / "src").mkdir()
    (root / "src" / "helper.py").write_text("def calc(x): return x*x")
    (root / "src" / "solve.py").write_text("""
import json, platform
from pathlib import Path
from helper import calc
args = json.loads(Path('input.json').read_text())
x = float(Path(args['samples']).read_text())
Path('result.json').write_text(json.dumps({'version':platform.python_version(),'metrics':{'area': calc(x)}}))
""")
    (root / "size.txt").write_text("8")
    manifest(root)
    return root


def manifest(root, **kw):
    data = dict(id="sample", label="面积", engine="python", entry="src/solve.py", parameters={},
                metrics={"area":{"unit":"mm²"}}, files={"samples":["size.txt"]})
    (root / "case.json").write_text(json.dumps({**data, **kw}, ensure_ascii=False), encoding="utf-8-sig")


def job(m):
    return dict(case_id=m["id"], engine=m["engine"], digest=m["digest"], params={"samples":"size.txt"})


def test_snapshot_isolated_entry(tmp_path, source):
    assert casebook.catalog(tmp_path) == {}
    m = casebook.register(tmp_path, source)
    assert m == casebook.catalog(tmp_path)["sample"] == casebook.get(tmp_path, "sample")
    assert m["available"] and len(m["digest"]) == 64
    with pytest.raises(FileExistsError):
        casebook.register(tmp_path, source)
    (source / "size.txt").write_text("9")
    folder = tmp_path / "run"
    folder.mkdir()
    args = casebook.prepare(tmp_path, folder, {**job(m), "entry":"invalid.py", "exe":"x"})
    assert args[0] == sys.executable
    subprocess.run(args, cwd=folder, shell=False, timeout=10, check=True)
    assert json.loads((folder / "result.json").read_text())["metrics"]["area"] == 64
    assert not (source / "result.json").exists()
    with pytest.raises(ValueError):
        casebook.prepare(tmp_path, folder, job(m))


@pytest.mark.parametrize("opts", [
    {"id":"../a"}, {"id":"con"}, {"engine":"app"}, {"engine":[]},
    {"entry":"../solve.py"}, {"entry":"size.txt"}, {"metrics":[]}, {"metrics":{}},
    {"parameters":{"x":{"type":"number","default":"bad"}}},
    {"files":{"samples":["not-found.csv"]}}, {"files":{"samples":"size.txt"}},
    {"inputs":["../test.txt"]}, {"inputs":["solve.py"]}, {"inputs":["src"]},
    {"artifacts":["NUL.csv"]}, {"artifacts":["RESULT.JSON"]}, {"artifacts":["input.json/f.csv"]},
    {"artifacts":["a.csv:extra"]}, {"inputs":["foo.csv"],"artifacts":["foo.csv"]},
    {"inputs":["size.txt"]}, {"artifacts":["SIZE.TXT/inside.csv"]}, {"inputs":["case.json"]},
    {"artifacts":["a.txt","A.txt"]}, {"artifacts":["dir/../../a.txt"]},
])
def test_bad_definition_no_publish(tmp_path, source, opts):
    manifest(source, **opts)
    with pytest.raises(ValueError):
        casebook.register(tmp_path, source)
    assert not casebook.catalog(tmp_path)


@pytest.mark.parametrize("name", ["solver.log", "manifest.json", "ASSESSMENT.JSON", ".agenthub.sha256"])
def test_reserved(tmp_path, source, name):
    (source / name).write_text("stale")
    with pytest.raises(ValueError):
        casebook.register(tmp_path, source)


def test_changed_package_and_job(tmp_path, source):
    m = casebook.register(tmp_path, source)
    run = tmp_path / "run"
    run.mkdir()
    for bad in (dict(engine="kratos"), dict(digest="abcd"), dict(params={"samples":"../private.txt"}),
                dict(case_id="../sample")):
        with pytest.raises(ValueError):
            casebook.prepare(tmp_path, run, dict(job(m), **bad))
    (tmp_path / "config/cases/sample/src/helper.py").write_text("wrong")
    assert not casebook.catalog(tmp_path)["sample"]["available"]
    with pytest.raises(ValueError):
        casebook.prepare(tmp_path, run, job(m))
    assert not list(run.iterdir())


def test_limits(source, tmp_path, monkeypatch):
    monkeypatch.setattr(casebook, "MAX_BYTES", 1)
    with pytest.raises(ValueError):
        casebook.register(tmp_path, source)


def test_hard_link(tmp_path, source):
    external = tmp_path / "private.txt"
    external.write_text("external")
    (source / "linked.txt").hardlink_to(external)
    with pytest.raises(ValueError):
        casebook.register(tmp_path, source)


@pytest.mark.parametrize("engine", ["matlab", "freecad", "kratos"])
def test_other_engine_argv(tmp_path, source, engine):
    (tmp_path / "config").mkdir()
    (tmp_path / "config/engines.json").write_text(json.dumps({engine: {"executable":sys.executable}}))
    if engine == "matlab":
        (source / "solve.m").write_text("disp(1)")
        manifest(source, engine=engine, entry="solve.m")
    else:
        manifest(source, engine=engine)
    m = casebook.register(tmp_path, source)
    folder = tmp_path / "job"
    folder.mkdir()
    args = casebook.prepare(tmp_path, folder, job(m))
    assert args[0] == sys.executable
    if engine == "matlab":
        assert args[1:4] == ["-sd", str(folder), "-batch"]
        assert "which('solve')" in args[4] and str(folder / "solve.m") in args[4]
        assert args[4].endswith(";solve")
    else:
        assert args[-1] == "src/solve.py"


@pytest.mark.parametrize("ext", [".p", ".mexw64", ".mexa64", ".mlx", ".mlapp", ".slx"])
def test_matlab_shadowing(tmp_path, source, ext):
    (source / "solve.m").write_text("disp(1)")
    (source / ("solve" + ext)).write_text("shadow")
    manifest(source, engine="matlab", entry="solve.m")
    with pytest.raises(ValueError, match="遮蔽"):
        casebook.register(tmp_path, source)


def test_cli(tmp_path, source):
    args = [sys.executable, "-X", "utf8", "-m", "agenthub.casebook"]
    register = subprocess.check_output(args + ["register", str(source), "--home", str(tmp_path)], timeout=15)
    listed = subprocess.check_output(args + ["list", "--home", str(tmp_path)], timeout=15)
    assert json.loads(register) == json.loads(listed)["sample"]
