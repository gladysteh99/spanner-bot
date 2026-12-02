"""Thin client for Meta's WhatsApp Cloud API."""

import hashlib
import hmac
import logging

import httpx

from app.config import Settings

log = logging.getLogger(__name__)


def signature_is_valid(raw_body: bytes, header: str | None, app_secret: str) -> bool:
    """Check Meta's X-Hub-Signature-256 header (HMAC-SHA256 of the raw body)."""
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.removeprefix("sha256="))


def extract_text_messages(payload: dict) -> list[dict]:
    """Pull {id, from, text} for each incoming text message. Ignores statuses etc."""
    out = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            for msg in change.get("value", {}).get("messages", []):
                if msg.get("type") == "text":
                    out.append({"id": msg["id"], "from": msg["from"], "text": msg["text"]["body"]})
    return out


async def send_text(settings: Settings, to: str, body: str) -> None:
    url = (
        f"https://graph.facebook.com/{settings.graph_api_version}"
        f"/{settings.whatsapp_phone_number_id}/messages"
    )
    payload = {
        "messaging_product": "whatsapp",
        "to": to,
        "type": "text",
        "text": {"body": body},
    }
    headers = {"Authorization": f"Bearer {settings.whatsapp_access_token}"}
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.post(url, json=payload, headers=headers)
    if resp.is_error:
        # Don't log the message body: it may contain personal data.
        log.error("send_text failed: status=%s body=%s", resp.status_code, resp.text[:300])
