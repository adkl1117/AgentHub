"""Portable checks and an explicit, offline real-engine acceptance run."""
import csv
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import pytest

from agenthub import casebook, contracts


ROOT = Path(__file__).resolve().parents[1] / "examples" / "research"
CASES = {"thermal": "python", "cantilever": "kratos", "section": "freecad", "modal": "matlab"}


def register_examples(home):
    return {key: casebook.register(home, ROOT / key) for key in CASES}


def execute(home, case, overrides, *, upstream=None):
    folder = Path(tempfile.mkdtemp(dir=home))
    job = dict(case_id=case["id"], engine=case["engine"], digest=case["digest"],
               params=contracts.parameters(case, overrides), metric_specs=case["metrics"],
               outputs=case["artifacts"])
    argv = casebook.prepare(home, folder, job)
    if upstream is not None:
        assert upstream.name in case["inputs"]
        shutil.copyfile(upstream, folder / upstream.name)
    env = dict(os.environ, OMP_NUM_THREADS="1", MKL_NUM_THREADS="1")
    if case["engine"] == "matlab":
        env["MATLAB_PREFDIR"] = tempfile.mkdtemp(dir=home)
    process = subprocess.run(argv, cwd=folder, env=env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    (folder / "solver.log").write_bytes(process.stdout)
    assert process.returncode == 0, process.stdout.decode("utf-8", "replace")[-2000:]
    return contracts.result(folder, job), folder


def test_research_examples_register(tmp_path):
    cases = register_examples(tmp_path)
    assert casebook.catalog(tmp_path) == cases
    for key, case in cases.items():
        assert case["id"] == key and case["engine"] == CASES[key]
        assert contracts.parameters(case, {})
    assert cases["section"]["artifacts"] == cases["modal"]["inputs"] == ["section.csv"]
    assert "inertia" in cases["section"]["metrics"]
    assert "inertia" in cases["modal"]["parameters"]
    for n in (0, 1.5, 257, False):
        with pytest.raises(ValueError):
            contracts.parameters(cases["cantilever"], {"elements": n})


@pytest.mark.parametrize("overrides, rate, prediction", [
    ({}, 2, 40),
    ({"series": "cool.csv", "gain": 2, "offset": -3}, -1, 47),
    ({"series": "warm.csv", "gain": 0.5, "offset": -6, "horizon": 0}, 1, 4),
])
def test_research_fit(tmp_path, overrides, rate, prediction):
    case = casebook.register(tmp_path, ROOT / "thermal")
    result, folder = execute(tmp_path, case, overrides)
    assert result["metrics"] == pytest.approx(dict(rate=rate, prediction=prediction))
    assert result["matrices"]["normal"] == [[6, 15], [15, 55]]
    with (folder / "fit.csv").open(newline="", encoding="utf-8") as stream:
        rows = list(csv.reader(stream))
    assert result["curves"]["fit"] == [list(map(float, row)) for row in rows[1:]]
    assert result["curves"]["observations"] == result["curves"]["fit"]
    assert result["artifacts"][0]["name"] == "fit.csv"


def check_installed_engines(config, home):
    """Opt in locally. A real MATLAB license and solver installations are required."""
    (home / "config").mkdir()
    shutil.copyfile(config, home / "config" / "engines.json")
    cases = register_examples(home)
    assert all(c["available"] for c in cases.values())
    fit, _ = execute(home, cases["thermal"], {})
    assert fit["metrics"]["prediction"] == pytest.approx(40)
    print("thermal", fit["version"], fit["metrics"])
    reference = 100 * 1000**3 / (3 * 210000 * 540000)
    for n in (1, 2, 4, 8, 16, 32, 256):
        beam, _ = execute(home, cases["cantilever"], {"elements": n})
        assert beam["metrics"]["tip"] / reference == pytest.approx(1 - 1/(4*n*n), rel=1e-10)
        assert beam["metrics"]["slope"] == pytest.approx(100 * 1000**2 / (2 * 210000 * 540000))
        assert len(beam["curves"]["deflection"]) == n + 1
        print("cantilever", beam["version"], n, beam["metrics"])
    section, folder = execute(home, cases["section"], {"length": 1200, "width": 40, "height": 70})
    inertia = 40 * 70**3 / 12
    assert section["metrics"] == pytest.approx(dict(inertia=inertia, area=2800, volume=3360000))
    print("section", section["version"], section["metrics"])
    for source in (None, folder / "section.csv"):
        params = {"inertia": section["metrics"]["inertia"]} if source else {}
        modal, _ = execute(home, cases["modal"], params, upstream=source)
        length, area, second_moment = (1.2, 0.0028, inertia) if source else (1, 0.0018, 540000)
        frequency = (1.875104068711961**2 / (2 * math.pi * length**2)
                     * math.sqrt(210e9 * second_moment * 1e-12 / (7850 * area)))
        assert modal["metrics"]["mass"] == pytest.approx(7850 * area * length)
        assert modal["metrics"]["frequency"] == pytest.approx(frequency, rel=1e-9)
        print("modal", modal["version"], modal["metrics"])


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engines", required=True, type=Path)
    config = parser.parse_args().engines
    if not __debug__:
        parser.error("Run with Python assertions enabled")
    home = Path(tempfile.mkdtemp(prefix="agenthub-research-"))
    print("Isolated outputs", home, flush=True)
    check_installed_engines(config, home)
