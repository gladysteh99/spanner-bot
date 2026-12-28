"""Thin client for Meta's WhatsApp Cloud API."""

import hashlib
import hmac
import logging
from dataclasses import dataclass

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


# What staff see for messages the bot can't read yet.
_PLACEHOLDERS = {
    "image": "[photo]",
    "video": "[video]",
    "audio": "[voice note]",
    "document": "[document]",
    "sticker": "[sticker]",
    "location": "[location]",
    "contacts": "[contact]",
}


def _body(msg: dict) -> str | None:
    kind = msg.get("type")
    if kind == "text":
        return (msg.get("text") or {}).get("body")
    if kind == "reaction":  # an emoji on an older message needs no answer
        return None
    caption = (msg.get(kind) or {}).get("caption") if kind in ("image", "video", "document") else ""
    return " ".join(x for x in (_PLACEHOLDERS.get(kind, "[unsupported message]"), caption) if x)


def _profile_name(contacts: list[dict]) -> str:
    return (contacts[0].get("profile") or {}).get("name") or "" if len(contacts) == 1 else ""


def extract_messages(payload: dict) -> list[dict]:
    """Pull {id, from, name, type, text} for each incoming message. Ignores statuses etc.

    Malformed or unexpected messages are skipped (never raised), and only their
    field names are logged, never values, since values are personal data.
    """
    out = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            contacts = value.get("contacts", [])
            for msg in value.get("messages", []):
                if msg.get("type") == "reaction":
                    continue
                sender = _sender(msg, contacts)
                text = _body(msg)
                if not (msg.get("id") and sender and text):
                    log.warning(
                        "skipped message: message keys=%s contact keys=%s",
                        sorted(msg),
                        [sorted(c) for c in contacts],
                    )
                    continue
                kind = "text" if msg.get("type") == "text" else str(msg.get("type"))[:20]
                out.append(
                    {
                        "id": msg["id"],
                        "from": sender,
                        "name": _profile_name(contacts),
                        "type": kind,
                        "text": text,
                    }
                )
    return out


def extract_statuses(payload: dict) -> list[tuple[str, str]]:
    """(message id, sent | delivered | read | failed) for messages we sent."""
    return [
        (status["id"], status["status"])
        for entry in payload.get("entry", [])
        for change in entry.get("changes", [])
        for status in change.get("value", {}).get("statuses", [])
        if status.get("id") and status.get("status")
    ]


def extract_failed_statuses(payload: dict) -> list[int]:
    """Error codes of messages Meta accepted but later failed to deliver.

    Example: 131047, plain text to someone who hasn't messaged us in 24 hours.
    """
    return [
        err.get("code")
        for entry in payload.get("entry", [])
        for change in entry.get("changes", [])
        for status in change.get("value", {}).get("statuses", [])
        if status.get("status") == "failed"
        for err in status.get("errors") or [{}]
    ]


@dataclass
class Sent:
    """Truthy if Meta accepted the message (delivery can still fail later)."""

    ok: bool
    wa_id: str | None = None

    def __bool__(self) -> bool:
        return self.ok


async def _send(settings: Settings, to: str, message: dict) -> Sent:
    """POST one message."""
    url = (
        f"https://graph.facebook.com/{settings.graph_api_version}"
        f"/{settings.whatsapp_phone_number_id}/messages"
    )
    payload = {"messaging_product": "whatsapp", "to": to, **message}
    headers = {"Authorization": f"Bearer {settings.whatsapp_access_token}"}
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(url, json=payload, headers=headers)
    except httpx.HTTPError as e:
        log.error("send failed: %s", type(e).__name__)
        return Sent(False)
    if resp.is_error:
        # Don't log the message body: it may contain personal data.
        log.error("send failed: status=%s body=%s", resp.status_code, resp.text[:300])
        return Sent(False)
    try:
        return Sent(True, resp.json()["messages"][0]["id"])
    except (ValueError, KeyError, IndexError, TypeError):
        return Sent(True)


async def send_text(settings: Settings, to: str, body: str) -> Sent:
    return await _send(settings, to, {"type": "text", "text": {"body": body}})


async def send_template(
    settings: Settings, to: str, name: str, lang: str, params: list[str]
) -> Sent:
    """Send an approved template; works outside the 24-hour window."""
    body = {"type": "body", "parameters": [{"type": "text", "text": p} for p in params]}
    template = {"name": name, "language": {"code": lang}, "components": [body]}
    return await _send(settings, to, {"type": "template", "template": template})
