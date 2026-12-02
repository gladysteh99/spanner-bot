import pytest
from fastapi.testclient import TestClient

from app import main
from app.config import Settings, get_settings

TEST_SETTINGS = Settings(
    whatsapp_verify_token="test-verify-token",
    whatsapp_app_secret="test-app-secret",
    whatsapp_access_token="test-access-token",
    whatsapp_phone_number_id="123456",
    graph_api_version="v23.0",
)


@pytest.fixture
def client():
    main.app.dependency_overrides[get_settings] = lambda: TEST_SETTINGS
    main._seen_ids.clear()
    yield TestClient(main.app)
    main.app.dependency_overrides.clear()
