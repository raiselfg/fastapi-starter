from unittest.mock import patch

import pytest

from app.core.config import Settings
from tests.fakes import make_settings

# app.main reads settings at import time. Never load local credentials in tests.
with patch("app.core.config.get_settings", return_value=make_settings()):
    import app.main  # noqa: F401


@pytest.fixture(autouse=True)
def clean_settings_env(monkeypatch):
    """Keep Settings construction hermetic: tests pass every field explicitly."""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
