import json
import logging
from typing import Annotated

from anyio import to_thread
from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse

from app import staff_api
from app.bot import echo, handle_message
from app.config import Settings, get_settings
from app.store import get_store
from app.whatsapp import (
    extract_failed_statuses,
    extract_messages,
    extract_statuses,
    signature_is_valid,
)

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

app = FastAPI(title="WhatsApp Repair Bot")
app.include_router(staff_api.router)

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
) -> Response:
    raw = await request.body()
    sig = request.headers.get("X-Hub-Signature-256")
    if not signature_is_valid(raw, sig, settings.whatsapp_app_secret):
        raise HTTPException(status_code=401, detail="bad signature")

    try:
        payload = json.loads(raw)
        messages = extract_messages(payload)
        statuses = extract_statuses(payload)
        for code in extract_failed_statuses(payload):
            log.error("message not delivered: code=%s", code)
    except Exception:
        # Never an error code: Meta would keep retrying a delivery we can't read.
        log.exception("could not parse webhook payload")
        return JSONResponse({"status": "ignored"})

    try:
        for msg in messages:
            # False means we already have it: Meta retries webhooks.
            if not await to_thread.run_sync(_save, settings, msg) or msg["type"] != "text":
                continue
            # Reply after returning 200, so Meta doesn't time out and retry.
            if settings.bot_mode == "claude":
                background.add_task(handle_message, settings, msg["from"])
            else:
                background.add_task(echo, settings, msg["from"], msg["text"])
        for wa_id, status in statuses:
            await to_thread.run_sync(get_store(settings.database_url).set_status, wa_id, status)
    except Exception as e:
        # Database trouble: ask Meta to send it again later, so no message is lost. Type only,
        # because database errors can quote the message.
        log.error("could not save webhook: %s", type(e).__name__)
        return JSONResponse({"status": "retry"}, status_code=503, background=background)

    return JSONResponse({"status": "received"}, background=background)


def _save(settings: Settings, msg: dict) -> bool:
    store = get_store(settings.database_url)
    return store.add_incoming(msg["id"], msg["from"], msg["name"], msg["type"], msg["text"])
