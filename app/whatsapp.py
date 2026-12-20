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


# Fields that may carry the sender. Meta has added newer sender formats over time,
# so fall back through them instead of assuming "from" is always present.
_SENDER_FIELDS = ("from", "from_user_id", "user_id", "wa_id")


def _sender(msg: dict, contacts: list[dict]) -> str | None:
    """Find the sender. Logs which field it came from (name only, never the value)."""
    for field in _SENDER_FIELDS:
        if msg.get(field):
            log.info("sender from message.%s", field)
            return msg[field]
    if len(contacts) == 1:  # one contact per webhook is the usual case
        c = contacts[0]
        for field in ("wa_id", "user_id"):
            if c.get(field):
                log.info("sender from contacts[0].%s", field)
                return c[field]
    return None


def extract_text_messages(payload: dict) -> list[dict]:
    """Pull {id, from, text} for each incoming text message. Ignores statuses etc.

    Malformed or unexpected messages are skipped (never raised), and only their
    field names are logged, never values, since values are personal data.
    """
    out = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            contacts = value.get("contacts", [])
            for msg in value.get("messages", []):
                if msg.get("type") != "text":
                    continue
                sender = _sender(msg, contacts)
                text = (msg.get("text") or {}).get("body")
                if not (msg.get("id") and sender and text):
                    log.warning(
                        "skipped text message: message keys=%s contact keys=%s",
                        sorted(msg),
                        [sorted(c) for c in contacts],
                    )
                    continue
                out.append({"id": msg["id"], "from": sender, "text": text})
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
