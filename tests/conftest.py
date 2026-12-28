import pytest
from fastapi.testclient import TestClient

from app import bot, main, staff_api
from app.config import Settings, get_settings

TEST_SETTINGS = Settings(
    _env_file=None,  # never pick up the real .env
    whatsapp_verify_token="test-verify-token",
    whatsapp_app_secret="test-app-secret",
    whatsapp_access_token="test-access-token",
    whatsapp_phone_number_id="123456",
    graph_api_version="v23.0",
)


@pytest.fixture(autouse=True)
def clean_slate(tmp_path, monkeypatch):
    """A fresh database and no leftovers from the previous test."""
    monkeypatch.setattr(TEST_SETTINGS, "database_url", f"sqlite:///{tmp_path}/test.db")
    for leftovers in (bot._locks, bot._last_alert, staff_api._failures):
        leftovers.clear()


@pytest.fixture
def client():
    main.app.dependency_overrides[get_settings] = lambda: TEST_SETTINGS
    yield TestClient(main.app)
    main.app.dependency_overrides.clear()
