import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server  # noqa: E402


@pytest.fixture(autouse=True)
def spike_prime(monkeypatch):
    """Every test starts with SPIKE Prime chosen; monkeypatch undoes what the test chooses."""
    monkeypatch.setattr(server, "ACTIVE", server.activate(server.KG.catalogue.load("single_kit", ["45678-1"])))
