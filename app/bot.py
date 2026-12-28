"""Turns incoming customer messages into Claude replies, alerting staff when needed, and
sends what staff type on the staff page."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict
from functools import lru_cache

import anyio
from anyio import to_thread

from app.booking import READY_TEXT, request_visit
from app.config import Settings
from app.gcal import get_calendar
from app.llm import HANDOFF_TEXT, UNAVAILABLE_TEXT, Brain
from app.store import Chat, Message, get_store
from app.whatsapp import send_template, send_text

log = logging.getLogger(__name__)

ALERT_COOLDOWN = 30 * 60  # seconds; one alert per customer and category
STAFF_PAUSE = 30 * 60  # seconds the bot stays quiet after a staff reply
READY_COOLDOWN = 12 * 3600  # seconds before the "pick a collection time" message can repeat

# In-memory: single worker only.
_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
_last_alert: dict[tuple[str, str], float] = {}


@lru_cache
def get_brain() -> Brain:
    return Brain()


def chat_link(settings: Settings, chat: Chat) -> str:
    """Where staff should open this chat: the staff page if it is on, else WhatsApp."""
    if settings.staff_logins and settings.render_external_url:
        return f"{settings.render_external_url.rstrip('/')}/staff#{chat.id}"
    digits = chat.phone.lstrip("+")
    return f"https://wa.me/{digits}" if digits.isdigit() else chat.phone


async def notify_staff(
    settings: Settings, chat: Chat, category: str, summary: str, dedupe: str = ""
) -> bool:
    """WhatsApp every staff number. True only if Meta accepted at least one alert, so the
    bot never tells a customer that staff were notified when nobody was.

    Repeats of the same `dedupe` key (default: the category) within the cooldown are skipped."""
    store = get_store(settings.database_url)
    await to_thread.run_sync(lambda: store.update_chat(chat.id, needs_reply=True))

    key = (chat.phone, dedupe or category)
    last = _last_alert.get(key)
    if last is not None and time.monotonic() - last < ALERT_COOLDOWN:
        return True  # staff already have this one

    # A customer who is also a staff number (testing) still gets the alert.
    numbers = [n.strip().lstrip("+") for n in settings.staff_whatsapp_numbers.split(",")]
    numbers = [n for n in numbers if n]
    if not numbers:
        log.error("staff alert not sent: STAFF_WHATSAPP_NUMBERS is empty")
        return False

    label = category.replace("_", " ")
    details = " ".join(f"{label}: {summary}".split())[:500]  # templates reject newlines
    link = chat_link(settings, chat)
    accepted = 0
    for number in numbers:
        if settings.staff_alert_template:
            sent = await send_template(
                settings,
                number,
                settings.staff_alert_template,
                settings.staff_alert_template_lang,
                [details, link],
            )
        else:
            body = f"🔔 Customer needs a reply\n{details}\nCustomer: {link}"
            sent = await send_text(settings, number, body)
        accepted += bool(sent)
    log.info("staff alert: category=%s accepted=%s/%s", category, accepted, len(numbers))
    if accepted:
        _last_alert[key] = time.monotonic()
    return accepted > 0


async def deliver(
    settings: Settings, chat: Chat, sender: str, body: str, staff_name: str = ""
) -> Message:
    """Send one message to the customer and save it, including when sending failed."""
    sent = await send_text(settings, chat.phone, body)
    store = get_store(settings.database_url)
    return await to_thread.run_sync(
        lambda: store.add_outgoing(
            chat.id, sender, body, ok=bool(sent), wa_id=sent.wa_id, staff_name=staff_name
        )
    )


async def echo(settings: Settings, phone: str, text: str) -> None:
    store = get_store(settings.database_url)
    chat = await to_thread.run_sync(lambda: store.chat_by_phone(phone))
    await deliver(settings, chat, "bot", f"Echo: {text}")


async def handle_message(settings: Settings, phone: str) -> None:
    """Answer everything this customer has sent that nobody has answered yet."""
    store = get_store(settings.database_url)
    async with _locks[phone]:  # one reply at a time per customer
        chat = await to_thread.run_sync(lambda: store.chat_by_phone(phone))
        newest = await to_thread.run_sync(lambda: store.newest_customer_id(chat.id))
        if newest <= chat.answered_id:
            return  # answered together with an earlier message
        if chat.paused_until > time.time():
            await to_thread.run_sync(lambda: store.update_chat(chat.id, needs_reply=True))
            return
        history = await to_thread.run_sync(lambda: store.history(chat))

        def on_handoff(category: str, summary: str) -> bool:
            # Brain runs in a worker thread; hop back to the event loop to send.
            return anyio.from_thread.run(notify_staff, settings, chat, category, summary)

        def on_booking(args: dict) -> tuple[bool, str]:
            return request_visit(
                args,
                customer=phone.lstrip("+"),
                link=chat_link(settings, chat),
                calendar=get_calendar(
                    settings.google_calendar_id, settings.google_service_account_file
                ),
                alert=lambda summary, key: anyio.from_thread.run(
                    notify_staff, settings, chat, "booking", summary, key
                ),
            )

        try:
            reply = await to_thread.run_sync(
                lambda: get_brain().reply(history, on_handoff=on_handoff, on_booking=on_booking)
            )
            answer, failed = reply.text, reply.failed
            log.info("reply: model=%s cost=$%.5f", reply.model, reply.cost_usd)
        except Exception as e:
            # Name only: the message could carry customer text.
            log.error("bot could not answer: %s", type(e).__name__)
            answer, failed = "", True

        if failed:
            notified = await notify_staff(settings, chat, "other", "The bot could not answer.")
            answer = HANDOFF_TEXT if notified else UNAVAILABLE_TEXT

        # Staff may have replied, or switched the bot off, while Claude was thinking.
        latest = await to_thread.run_sync(lambda: store.chat(chat.id))
        if latest.paused_until > time.time():
            log.info("reply dropped: staff took over")
            return
        await deliver(settings, chat, "bot", answer)
        await to_thread.run_sync(lambda: store.update_chat(chat.id, answered_id=newest))


async def staff_reply(settings: Settings, chat: Chat, text: str, staff_name: str) -> Message:
    """Send a staff message exactly as typed, and keep the bot quiet for a while."""
    store = get_store(settings.database_url)
    newest = await to_thread.run_sync(lambda: store.newest_customer_id(chat.id))
    # Pause before sending, so the bot can't slip in a reply of its own.
    until = max(chat.paused_until, time.time() + STAFF_PAUSE)
    await to_thread.run_sync(lambda: store.update_chat(chat.id, paused_until=until))
    message = await deliver(settings, chat, "staff", text, staff_name)
    if message.status != "failed":
        await to_thread.run_sync(
            lambda: store.update_chat(chat.id, needs_reply=False, answered_id=newest)
        )
    return message


async def follow_up_if_ready(settings: Settings, chat: Chat) -> None:
    """After a staff message: if it says the car is ready, send the booking link to collect it."""
    if settings.bot_mode != "claude":
        return
    store = get_store(settings.database_url)
    recent = await to_thread.run_sync(lambda: store.messages(chat.id, 20))
    since = time.time() - READY_COOLDOWN
    if any(m.body in READY_TEXT.values() and m.created_at > since for m in recent):
        return
    transcript = "\n".join(f"{m.sender}: {m.body}" for m in recent[-10:])
    try:
        language = await to_thread.run_sync(lambda: get_brain().car_ready(transcript))
    except Exception as e:
        log.error("ready check failed: %s", type(e).__name__)
        return
    if language:
        await deliver(settings, chat, "bot", READY_TEXT[language])
