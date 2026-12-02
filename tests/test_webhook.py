import hashlib
import hmac
import json

import httpx
import respx

from tests.conftest import TEST_SETTINGS

SEND_URL = "https://graph.facebook.com/v23.0/123456/messages"


def sign(body: bytes) -> str:
    digest = hmac.new(TEST_SETTINGS.whatsapp_app_secret.encode(), body, hashlib.sha256)
    return "sha256=" + digest.hexdigest()


def text_payload(msg_id: str = "wamid.1", text: str = "hello") -> bytes:
    payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "messages": [
                                {
                                    "from": "60123456789",
                                    "id": msg_id,
                                    "type": "text",
                                    "text": {"body": text},
                                }
                            ],
                        },
                    }
                ]
            }
        ],
    }
    return json.dumps(payload).encode()


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_verify_ok(client):
    r = client.get(
        "/webhook",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": "test-verify-token",
            "hub.challenge": "42",
        },
    )
    assert r.status_code == 200
    assert r.text == "42"


def test_verify_wrong_token(client):
    r = client.get(
        "/webhook",
        params={"hub.mode": "subscribe", "hub.verify_token": "nope", "hub.challenge": "42"},
    )
    assert r.status_code == 403


def test_post_rejects_bad_signature(client):
    body = text_payload()
    r = client.post("/webhook", content=body, headers={"X-Hub-Signature-256": "sha256=bad"})
    assert r.status_code == 401


def test_post_rejects_missing_signature(client):
    r = client.post("/webhook", content=text_payload())
    assert r.status_code == 401


@respx.mock
def test_post_echoes_text(client):
    route = respx.post(SEND_URL).mock(return_value=httpx.Response(200, json={}))
    body = text_payload(text="hello")
    r = client.post("/webhook", content=body, headers={"X-Hub-Signature-256": sign(body)})
    assert r.status_code == 200
    assert route.call_count == 1
    sent = json.loads(route.calls[0].request.content)
    assert sent["to"] == "60123456789"
    assert sent["text"]["body"] == "Echo: hello"


@respx.mock
def test_duplicate_message_ignored(client):
    route = respx.post(SEND_URL).mock(return_value=httpx.Response(200, json={}))
    body = text_payload(msg_id="wamid.dup")
    headers = {"X-Hub-Signature-256": sign(body)}
    client.post("/webhook", content=body, headers=headers)
    client.post("/webhook", content=body, headers=headers)
    assert route.call_count == 1


@respx.mock
def test_status_update_sends_nothing(client):
    route = respx.post(SEND_URL).mock(return_value=httpx.Response(200, json={}))
    payload = {"entry": [{"changes": [{"value": {"statuses": [{"id": "x"}]}}]}]}
    body = json.dumps(payload).encode()
    r = client.post("/webhook", content=body, headers={"X-Hub-Signature-256": sign(body)})
    assert r.status_code == 200
    assert route.call_count == 0
