"""The staff page and the API behind it: every chat, replying as staff, bot on/off.

Login names and passwords come from STAFF_LOGINS. Without it the page and API are off.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import time
from collections import deque
from pathlib import Path
from typing import Annotated

from anyio import to_thread
from fastapi import APIRouter, BackgroundTasks, Cookie, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.bot import follow_up_if_ready, staff_reply
from app.config import Settings, get_settings
from app.store import FOREVER, REPLY_WINDOW, Chat, Message, Store, get_store

log = logging.getLogger(__name__)
router = APIRouter()

STATIC = Path(__file__).parent / "static"
COOKIE = "staff_session"
SESSION_LENGTH = 7 * 24 * 3600
MIN_PASSWORD = 12
MAX_FAILURES, FAILURE_WINDOW = 10, 10 * 60  # wrong passwords allowed per 10 minutes, all staff

_failures: deque[float] = deque()

SettingsDep = Annotated[Settings, Depends(get_settings)]


# ---------------------------------------------------------------- login


def logins(settings: Settings) -> dict[str, str]:
    """{name: password}; entries with a short password are refused."""
    out = {}
    for entry in settings.staff_logins.split(","):
        name, _, password = entry.strip().partition(":")
        if name and len(password) >= MIN_PASSWORD:
            out[name.strip().lower()] = password
        elif entry.strip():
            log.error("STAFF_LOGINS: an entry was ignored (need name:password, 12+ characters)")
    return out


def _sign(settings: Settings, name: str, password: str, expires: int) -> str:
    # The password is part of the key, so changing it logs that person out everywhere.
    key = f"{settings.whatsapp_app_secret}|{password}".encode()
    return hmac.new(key, f"{name}|{expires}".encode(), hashlib.sha256).hexdigest()


def current_staff(settings: SettingsDep, session: Annotated[str, Cookie(alias=COOKIE)] = "") -> str:
    """The logged-in staff name, or 401."""
    name, _, rest = session.partition("|")
    expires, _, signature = rest.partition("|")
    password = logins(settings).get(name)
    if password and expires.isdigit() and int(expires) > time.time():
        expected = _sign(settings, name, password, int(expires))
        if hmac.compare_digest(expected.encode(), signature.encode()):
            return name
    raise HTTPException(401, "Please log in.")


def no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


StaffDep = Annotated[str, Depends(current_staff)]
api = APIRouter(prefix="/api", dependencies=[Depends(no_store)])


class Login(BaseModel):
    name: str = Field(max_length=50)
    password: str = Field(max_length=200)


@api.post("/login")
def login(body: Login, request: Request, response: Response, settings: SettingsDep) -> dict:
    now = time.time()
    while _failures and _failures[0] < now - FAILURE_WINDOW:
        _failures.popleft()
    if len(_failures) >= MAX_FAILURES:
        raise HTTPException(429, "Too many wrong passwords. Try again in 10 minutes.")

    name = body.name.strip().lower()
    password = logins(settings).get(name, "")
    if not hmac.compare_digest(password.encode(), body.password.encode()) or not password:
        _failures.append(now)
        raise HTTPException(401, "Wrong name or password.")

    expires = int(now) + SESSION_LENGTH
    https = "https" in (request.url.scheme, request.headers.get("x-forwarded-proto"))
    response.set_cookie(
        COOKIE,
        f"{name}|{expires}|{_sign(settings, name, password, expires)}",
        max_age=SESSION_LENGTH,
        httponly=True,
        secure=https,
        samesite="strict",
    )
    return {"name": name}


@api.post("/logout")
def logout(response: Response) -> dict:
    response.delete_cookie(COOKIE)
    return {"ok": True}


@api.get("/me")
def me(staff: StaffDep) -> dict:
    return {"name": staff}


# ---------------------------------------------------------------- chats


def _store(settings: SettingsDep) -> Store:
    return get_store(settings.database_url)


StoreDep = Annotated[Store, Depends(_store)]


def _chat_or_404(chat_id: int, store: StoreDep, _: StaffDep) -> Chat:
    chat = store.chat(chat_id)
    if chat is None:
        raise HTTPException(404, "Chat not found.")
    return chat


ChatDep = Annotated[Chat, Depends(_chat_or_404)]


def _message_json(m: Message) -> dict:
    return {
        "id": m.id,
        "sender": m.sender,
        "staff_name": m.staff_name,
        "type": m.type,
        "text": m.body,
        "status": m.status,
        "at": m.created_at,
    }


def _chat_json(chat: Chat, last: Message | None = None) -> dict:
    now = time.time()
    return {
        "id": chat.id,
        "phone": chat.phone,
        "name": chat.name,
        "needs_reply": chat.needs_reply,
        "bot_on": chat.paused_until <= now,
        # None while the bot is on, or off until someone turns it on.
        "bot_back_at": chat.paused_until if now < chat.paused_until < FOREVER else None,
        "can_reply": now - chat.last_customer_at < REPLY_WINDOW,
        "last": _message_json(last) if last else None,
    }


@api.get("/chats")
def list_chats(store: StoreDep, _: StaffDep) -> list[dict]:
    """Every chat: waiting for a person first, then newest."""
    return [_chat_json(chat, last) for chat, last in store.chats()]


@api.get("/chats/{chat_id}")
def read_chat(chat: ChatDep, store: StoreDep) -> dict:
    """One chat with its newest 200 messages, oldest first."""
    return {**_chat_json(chat), "messages": [_message_json(m) for m in store.messages(chat.id)]}


class Reply(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


@api.post("/chats/{chat_id}/messages")
async def send_reply(
    body: Reply, chat: ChatDep, staff: StaffDep, settings: SettingsDep, background: BackgroundTasks
) -> dict:
    """Send a message to the customer from the bot's number, exactly as typed."""
    text = body.text.strip()
    if not text:
        raise HTTPException(422, "Type a message first.")
    if time.time() - chat.last_customer_at >= REPLY_WINDOW:
        raise HTTPException(
            409, "WhatsApp only allows replies within 24 hours of the customer's last message."
        )
    message = await staff_reply(settings, chat, text, staff)
    if message.status == "failed":
        raise HTTPException(502, "WhatsApp didn't accept the message. Please try again.")
    background.add_task(follow_up_if_ready, settings, chat)
    return _message_json(message)


class BotSwitch(BaseModel):
    on: bool


@api.post("/chats/{chat_id}/bot")
def switch_bot(body: BotSwitch, chat: ChatDep, store: StoreDep) -> dict:
    """Turn the bot on or off for this chat. Off lasts until someone turns it on again."""
    store.update_chat(chat.id, paused_until=0.0 if body.on else FOREVER)
    return _chat_json(store.chat(chat.id))


@api.post("/chats/{chat_id}/done")
def mark_done(chat: ChatDep, store: StoreDep) -> dict:
    """Clear the "needs a reply" mark without sending anything."""
    store.update_chat(chat.id, needs_reply=False)
    return _chat_json(store.chat(chat.id))


router.include_router(api)


# ---------------------------------------------------------------- page

_PAGE_FILES = {"": "staff.html", "staff.js": "staff.js", "staff.css": "staff.css"}
_PAGE_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Robots-Tag": "noindex",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-cache",
}


@router.get("/staff", include_in_schema=False)
@router.get("/staff/{name}", include_in_schema=False)
async def page(settings: SettingsDep, name: str = "") -> FileResponse:
    if name not in _PAGE_FILES or not await to_thread.run_sync(logins, settings):
        raise HTTPException(404)
    return FileResponse(STATIC / _PAGE_FILES[name], headers=_PAGE_HEADERS)
