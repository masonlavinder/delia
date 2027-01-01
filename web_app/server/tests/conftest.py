import pathlib
import sys

import pytest

SERVER = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(SERVER), str(SERVER.parents[1] / "matrix")]


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """A fresh library, and no real credentials: no test may reach a service."""
    for name in ("ANTHROPIC_API_KEY", "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN",
                 "PANEL_AI_PROVIDER", "PANEL_AI_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PANEL_LIBRARY_DIR", str(tmp_path / "library"))
