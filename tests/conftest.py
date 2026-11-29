import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agenthub.config import Settings  # noqa: E402
from agenthub.server import Hub  # noqa: E402
from agenthub.store import Store  # noqa: E402

FAKE = str(Path(__file__).with_name("fake_agent.py"))


@pytest.fixture
def specs():
    return {"fake": {"cmd": [sys.executable, FAKE], "prompt_via": "stdin", "parse": "json:result"}}


@pytest.fixture
def specs2():
    """两个平台，用来测「审查换人」。"""
    spec = {"cmd": [sys.executable, FAKE], "prompt_via": "stdin", "parse": "json:result"}
    return {"fake": dict(spec), "fake2": dict(spec)}


def make_rules(project_path: str = "", checks=None) -> dict:
    return {
        "tiers": {"light": ["fake"], "code": ["fake", "fake2"], "review": ["fake", "fake2"]},
        "projects": {"demo": {"path": project_path, "base": "main", "checks": checks or []}},
        "rules": [
            {"id": "change", "match": {"kind": ["change"]}, "skill": "issue-triage",
             "tier": "light", "mode": "pr", "max_fix_rounds": 2},
            {"id": "issue", "match": {"kind": ["issue", "bug"]}, "skill": "issue-triage",
             "tier": "light", "mode": "readonly", "max_retries": 2, "dedupe_window_min": 10},
            {"id": "patrol", "match": {"source": ["schedule"], "kind": ["patrol"]},
             "skill": "repo-patrol", "tier": "light"},
        ],
    }


@pytest.fixture
def hub(tmp_path, specs):
    s = Settings(home=tmp_path)
    return Hub(s, store=Store(tmp_path / "hub.db"), agents=specs, rules=make_rules())
