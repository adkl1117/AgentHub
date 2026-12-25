"""Optional end-to-end export check. Requires Node Playwright and Edge."""
import asyncio
import csv
import json
from pathlib import Path
import subprocess
import sys
import tempfile

import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agenthub.config import Settings
from agenthub.instance import bind_socket
from agenthub.server import Hub, build_app
from test_case_jobs import register
from test_engineering import idle


async def run(home):
    sock = bind_socket("127.0.0.1", 0)
    port = sock.getsockname()[1]
    h = Hub(Settings(home=home, port=port), agents={}, rules={})
    register(h, metrics={"tip":{"unit":"mm"},"stress":{"unit":"MPa"}}, code="""
import json
x=json.load(open("input.json"))["x"]
json.dump({"version":"1","metrics":{"tip":1-1/x**2,"stress":10*x}},open("result.json","w"))
""")
    lab = h.engineering
    experiment = lab.experiments.start(project="two",case_id="case",axes={"x":[2,4]},metric="tip",
                                       reference=1,convergence="x",rtol=.1)
    await idle(lab)
    batch = h.series.start(project="loop",nodes=[dict(name="n",case_id="case")],metric="n.tip",mode="loop",
                           axes={"n.x":[2,4,8,16]},reference=1,rtol=.02)
    await h.series.tasks[batch["id"]][0]
    for i in range(3):
        lab.submit(project="test"+str(i),case_id="case")
    await idle(lab)
    server=uvicorn.Server(uvicorn.Config(build_app(h),host="127.0.0.1",port=port,log_level="error"))
    serving=asyncio.create_task(server.serve(sockets=[sock]))
    try:
        while not server.started:
            if serving.done():
                return await serving
            await asyncio.sleep(.05)
        await asyncio.to_thread(subprocess.run,["node",str(Path(__file__).with_suffix(".cjs")),str(port),
                                                str(home),batch["id"],experiment["id"]],check=True,timeout=70)
        records=json.loads((home/"report.json").read_text(encoding="utf-8"))
        assert len(records)==2
        expected={}
        for d in records:
            assert len(d["sources"])==len(d["rows"])
            for job in d["sources"]:
                raw=lab.get(job["job_id"])
                assert job["metrics"]==raw["metrics"]
                for k,v in raw["metrics"].items():
                    unit=raw["metric_specs"][k]["unit"]
                    assert job["units"][k]==unit
                    expected[(raw["id"],k)]=(v,unit)
        with (home/"report.csv").open(encoding="utf-8-sig",newline="") as src:
            rows=list(csv.DictReader(src))
        assert len(rows)==len(expected)==10
        assert {(r["job_id"],r["metric"]):(float(r["value"]),r["unit"]) for r in rows}==expected
        assert all(not r["accepted"] and not r["reference"] for r in rows if r["metric"]=="stress")
        retries=json.loads((home/"retry.json").read_text(encoding="utf-8"))[0]
        assert [j["attempt"] for j in retries["sources"]]==[2,1,1]
        assert "stress" not in retries["sources"][0]["metrics"]
        with (home/"retry.csv").open(encoding="utf-8-sig",newline="") as src:
            retry_rows={(r["job_id"],r["metric"]):r["value"] for r in csv.DictReader(src)}
        assert retry_rows["retry","stress"]=="" and retry_rows["retry","tip"]=="0.96875"
        assert retry_rows[retries["sources"][1]["job_id"],"stress"]=="20"
        print("All 10 values and units verified in CSV and JSON against five original jobs")
    finally:
        server.should_exit=True
        await serving
        h.store._db.close()


if __name__=="__main__":
    with tempfile.TemporaryDirectory() as root:
        asyncio.run(run(Path(root)))
