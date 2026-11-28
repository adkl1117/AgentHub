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
def hub(tmp_path, specs):
    s = Settings(home=tmp_path)
    return Hub(s, store=Store(tmp_path / "hub.db"), agents=specs)
