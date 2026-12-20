import json
import logging
from typing import Annotated

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Query, Request, Response

from app.config import Settings, get_settings
from app.whatsapp import extract_text_messages, send_text, signature_is_valid

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

app = FastAPI(title="WhatsApp Repair Bot")

# Meta retries webhooks; skip message ids we've already handled.
# In-memory for M1 only; moves to Postgres (unique message id) in M2.
_seen_ids: set[str] = set()

SettingsDep = Annotated[Settings, Depends(get_settings)]


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/webhook")
def verify_webhook(
    settings: SettingsDep,
    mode: Annotated[str, Query(alias="hub.mode")],
    token: Annotated[str, Query(alias="hub.verify_token")],
    challenge: Annotated[str, Query(alias="hub.challenge")],
) -> Response:
    """Meta's one-time handshake: echo the challenge if the token matches."""
    if mode == "subscribe" and token == settings.whatsapp_verify_token:
        return Response(content=challenge, media_type="text/plain")
    raise HTTPException(status_code=403, detail="verification failed")


@app.post("/webhook")
async def receive_webhook(
    request: Request,
    background: BackgroundTasks,
    settings: SettingsDep,
) -> dict:
    raw = await request.body()
    sig = request.headers.get("X-Hub-Signature-256")
    if not signature_is_valid(raw, sig, settings.whatsapp_app_secret):
        raise HTTPException(status_code=401, detail="bad signature")

    try:
        messages = extract_text_messages(json.loads(raw))
    except Exception:
        # Never return 500: Meta would keep retrying the same delivery.
        log.exception("could not parse webhook payload")
        return {"status": "ignored"}

    for msg in messages:
        if msg["id"] in _seen_ids:
            continue
        _seen_ids.add(msg["id"])
        # Reply after returning 200, so Meta doesn't time out and retry.
        background.add_task(send_text, settings, msg["from"], f"Echo: {msg['text']}")

    return {"status": "received"}
