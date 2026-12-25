import json
import subprocess
import sys

import pytest

from agenthub.engines import catalog, prepare


PARAMS = dict(length=1200, area=125, young=210000, force=8000)


def configure(home, data):
    (home / "config").mkdir(exist_ok=True)
    (home / "config/engines.json").write_text(json.dumps(data), encoding="utf-8-sig")


def solve(tmp_path, engine, **kwargs):
    folder = tmp_path / "求解 1"
    folder.mkdir()
    (folder / "manifest.json").write_text("{}", encoding="utf-8")
    argv = prepare(tmp_path, engine, folder, kwargs)
    subprocess.run(argv, cwd=folder, shell=False, timeout=15, check=True)
    return json.loads((folder / "result.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("force", [0.125, 8000, 1e9])
def test_python_displacement(tmp_path, force):
    result = solve(tmp_path, "python", **{**PARAMS, "force": force})
    assert result["value"] == pytest.approx(force * 1200 / (210000 * 125), rel=1e-10, abs=0)
    assert result["version"]


@pytest.mark.parametrize("bad", [True, "1", 0, -2, float("nan"), float("inf"), None, 10**400])
def test_positive_finite_numbers_only(tmp_path, bad):
    with pytest.raises(ValueError):
        prepare(tmp_path, "python", tmp_path, {**PARAMS, "area": bad})
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("bad", [{"cmd": "echo"}, {}, {**PARAMS, "code": "pass"}, []])
def test_fixed_schema(tmp_path, bad):
    with pytest.raises(ValueError):
        prepare(tmp_path, "python", tmp_path, bad)
    with pytest.raises(ValueError):
        prepare(tmp_path, "../python", tmp_path, PARAMS)
    assert not list(tmp_path.iterdir())


def test_preexisting_output_rejected(tmp_path):
    output = tmp_path / "result.json"
    output.write_text("stale")
    with pytest.raises(ValueError):
        prepare(tmp_path, "python", tmp_path, PARAMS)
    assert output.read_text() == "stale"


def test_unavailable(tmp_path):
    profiles = catalog(tmp_path)
    assert set(profiles) == {"python", "kratos", "freecad", "matlab"}
    assert profiles["python"]["available"]
    assert not profiles["kratos"]["available"]
    for data in ([[1]], {"kratos": {"executable": "python"}}, {"kratos": None},
                 {"kratos": {"executable": sys.executable, "script": "bad.py"}}):
        configure(tmp_path, data)
        assert not catalog(tmp_path)["kratos"]["available"]
        with pytest.raises(ValueError):
            prepare(tmp_path, "kratos", tmp_path, PARAMS)


def test_custom_python_profile(tmp_path):
    script = tmp_path / "trusted script.py"
    script.write_text(
        'import json, pathlib\n'
        'data = json.loads(pathlib.Path("input.json").read_text())\n'
        'v = data["force"] * data["length"] / (data["young"] * data["area"])\n'
        'pathlib.Path("result.json").write_text(json.dumps(dict(value=v,version="local")))\n',
        encoding="utf-8",
    )
    profile = dict(label="example", executable=sys.executable, script=str(script))
    for invalid in (dict(executable="my-python"), dict(script=script.name),
                    dict(script=str(tmp_path / "unknown.py")), dict(args=["-c", "pass"])):
        configure(tmp_path, {"local": {**profile, **invalid}})
        assert not catalog(tmp_path)["local"]["available"]
    configure(tmp_path, {"local": profile})
    assert catalog(tmp_path)["local"] == dict(available=True, label="example",
                                              executable=sys.executable, reason="")
    result = solve(tmp_path, "local", **PARAMS)
    assert result == dict(value=8000 * 1200 / (125 * 210000), version="local")


@pytest.mark.parametrize("engine", ["kratos", "freecad", "matlab"])
def test_generated_scripts_do_not_embed_input(tmp_path, engine):
    configure(tmp_path, {engine: {"executable": sys.executable}})
    folder = tmp_path / "task"
    folder.mkdir()
    cmd = prepare(tmp_path, engine, folder, PARAMS)
    assert cmd[0] == sys.executable
    script, = folder.glob("agenthub_bar.*")
    source = script.read_text(encoding="utf-8")
    assert "210000" not in source and "input.json" in source and "result.json" in source
    if engine != "matlab":
        compile(source, str(script), "exec")
    else:
        assert cmd[-2:] == ["-batch", "agenthub_bar"]
