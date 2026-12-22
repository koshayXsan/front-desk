import os

import pytest


@pytest.fixture(autouse=True)
def no_real_services(monkeypatch):
    """Tests must never reach the real database or Gemini, even if .env is filled in."""
    from server import config
    monkeypatch.setattr(config, "DATABASE_URL", os.getenv("TEST_DATABASE_URL", ""))
    for name in ("GEMINI_API_KEY", "ADMIN_PASSWORD", "ALERT_WEBHOOK_URL"):
        monkeypatch.setattr(config, name, "")
