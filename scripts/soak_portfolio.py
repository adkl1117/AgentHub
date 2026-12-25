"""Exercise three local projects, periodic reports and restore in a fresh test home."""
import argparse
import asyncio
import json
from pathlib import Path
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agenthub.backup import create, restore
from agenthub.config import Settings
from agenthub.server import Hub


async def run(home, duration):
    hub = Hub(Settings(home=home), agents={}, rules={})
    lab, portfolio = hub.engineering, hub.portfolio
    portfolio.interval = 15
    portfolio.start()
    start = time.monotonic()
    portfolio.configure("A", 1, 1, 0)
    portfolio.configure("B", 5, 2, 0)
    reports, studies = set(), []
    try:
        while time.monotonic() - start < duration:
            portfolio.configure("C", 9, 2, 1)
            for name in "ABC":
                study = lab.studies.start(project=name, engine="python",
                                          axes={"force": [100 + 2 * len(studies), 250]}, timeout_sec=10)
                studies.append(study["id"])
            c = next(p for p in portfolio.snapshot()["projects"] if p["project"] == "C")
            assert c["blocked"] == 2
            portfolio.configure("C", 9, 2, 0)
            deadline = time.monotonic() + 90
            while lab.live:
                busy = [j for j in lab.active() if j["status"] == "running"]
                assert len(busy) <= 2 and sum(j["threads"] for j in busy) <= 4
                assert sum(j["threads"] for j in busy if j["project"] == "A") <= 1
                assert time.monotonic() < deadline, "Queue stalled"
                await asyncio.sleep(.075)
            assert not lab.active()
            assert all(lab.studies.detail(sid)["accepted"] == 2 for sid in studies[-3:])
            if portfolio.path.exists():
                reports.add(json.loads(portfolio.path.read_text(encoding="utf8"))["generated_at"])
            await asyncio.sleep(min(4, max(0, duration - (time.monotonic() - start))))
    finally:
        await lab.close()
        await portfolio.close()
    snapshot = portfolio.snapshot()
    assert not portfolio.error and len(reports) >= duration // 20
    assert sum(i["done"] for i in snapshot["projects"]) == len(studies) * 2
    archive = home / "snapshot.zip"
    meta = create(home, archive)
    target = home / "restored"
    restore(archive, target)
    other = Hub(Settings(home=target), agents={}, rules={})
    assert other.portfolio.snapshot()["projects"] == snapshot["projects"]
    assert all(other.engineering.studies.detail(sid)["accepted"] == 2 for sid in studies)
    summary = dict(seconds=time.monotonic() - start, jobs=len(studies) * 2, studies=len(studies),
                   reports=len(reports), restored_files=len(meta["files"]), accounts=snapshot["projects"])
    (home / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf8")
    print(json.dumps(summary))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=325)
    args = parser.parse_args()
    if args.seconds <= 0 or not __debug__:
        parser.error("Use a positive duration with Python assertions enabled")
    root = Path(tempfile.mkdtemp(prefix="agenthub-soak-"))
    print(root, flush=True)
    asyncio.run(run(root, args.seconds))
