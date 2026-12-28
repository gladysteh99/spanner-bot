"""Visit requests: check the time against opening hours, pencil it into the calendar, alert
staff. Nothing is ever confirmed here; staff do that."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, time, timedelta, timezone

from app.gcal import CalendarError, WorkshopCalendar

MYT = timezone(timedelta(hours=8))  # Malaysia has no daylight saving
OPENS, CLOSES = time(9), time(18)
COLLECT_FROM = time(10)
CLOSED_WEEKDAY = 6  # Sunday
MAX_DAYS_AHEAD = 90

BOOKING_LINK = "https://calendar.app.google/4JkUHGFqF4dUXHPo7"  # also in prompts/faq.md
# Sent after staff tell a customer their car is ready. Fixed wording, so the link is always right.
READY_TEXT = {
    "en": f"You can pick a time to collect your car here: {BOOKING_LINK}\n"
    "Please pick a slot from 10am onwards.",
    "ms": f"You boleh pilih masa untuk ambil kereta di sini: {BOOKING_LINK}\n"
    "Tolong pilih slot dari 10 pagi ke atas ya.",
    "zh": f"你可以在这里选时间来拿车：{BOOKING_LINK}\n请选早上 10 点以后的时间。",
}

PURPOSES = ["inspection", "repair", "windscreen", "claim_documents", "collect_car", "other"]

BOOKING_TOOL = {
    "name": "book_appointment",
    "description": (
        "Save the day and time a customer wants to visit the workshop, and alert staff. Use it "
        "once the customer has given both a day and a time. It only saves a request: staff "
        "confirm it afterwards. The result says what was saved and what to tell the customer."
    ),
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {
            "date": {"type": "string", "description": "YYYY-MM-DD, Malaysia time"},
            "time": {"type": "string", "description": "HH:MM, 24-hour, Malaysia time"},
            "purpose": {"type": "string", "enum": PURPOSES},
            "car": {
                "type": "string",
                "description": "Car model and plate from this chat; empty string if not known",
            },
            "note": {
                "type": "string",
                "description": "Few English words for staff, e.g. 'front bumper dented'; or empty",
            },
            "is_change": {
                "type": "boolean",
                "description": "true if this replaces a visit time they asked for earlier",
            },
        },
        "required": ["date", "time", "purpose", "car", "note", "is_change"],
        "additionalProperties": False,
    },
}

# (summary, dedupe key) -> True only if staff were really alerted
AlertHandler = Callable[[str, str], bool]


def day_label(d: datetime) -> str:
    return f"{d:%A} {d.day} {d:%B %Y}"


def when_label(d: datetime) -> str:
    return f"{day_label(d)}, {d.hour % 12 or 12}:{d:%M}{'am' if d.hour < 12 else 'pm'}"


def date_context(now: datetime | None = None) -> str:
    """Tells Claude today's date and the coming week, so "tomorrow" or "Saturday" is right."""
    now = (now or datetime.now(MYT)).astimezone(MYT)
    names = {0: " (today)", 1: " (tomorrow)"}
    days = []
    for i in range(8):
        d = now + timedelta(days=i)
        closed = ", closed" if d.weekday() == CLOSED_WEEKDAY else ""
        days.append(f"- {d:%Y-%m-%d} {d:%A}{names.get(i, '')}{closed}")
    return f"It is now {when_label(now)} in Malaysia. The coming days:\n" + "\n".join(days)


def check_time(
    date: str, clock: str, now: datetime, purpose: str = ""
) -> tuple[datetime | None, str]:
    """(start, "") if the shop could be open then, else (None, reason for Claude)."""
    try:
        start = datetime.strptime(f"{date} {clock}", "%Y-%m-%d %H:%M").replace(tzinfo=MYT)
    except ValueError:
        return None, "The date or time wasn't readable. Ask the customer for the day and time."
    if start <= now:
        return None, f"{when_label(start)} has already passed. Ask for another time."
    if start > now + timedelta(days=MAX_DAYS_AHEAD):
        return None, "That is too far ahead. Ask for a day within the next 3 months."
    if start.weekday() == CLOSED_WEEKDAY:
        return None, "The shop is closed on Sundays. Ask for another day."
    if not OPENS <= start.time() < CLOSES:
        return None, "The shop is open 9am to 6pm. Ask for a time within those hours."
    if purpose == "collect_car" and start.time() < COLLECT_FROM:
        return None, "Cars can only be collected from 10am. Ask for a time from 10am onwards."
    return start, ""


def request_visit(
    args: dict,
    *,
    customer: str,
    link: str,
    calendar: WorkshopCalendar | None,
    alert: AlertHandler,
    now: datetime | None = None,
) -> tuple[bool, str]:
    """Runs one book_appointment call. Returns (ok, what to tell Claude)."""
    now = now or datetime.now(MYT)
    start, problem = check_time(args["date"], args["time"], now, args["purpose"])
    if start is None:
        return False, f"Not saved. {problem}"

    when = when_label(start)
    purpose = args["purpose"].replace("_", " ")
    car, note = (" ".join(args[k].split())[:120] for k in ("car", "note"))
    title = ", ".join(x for x in (car, purpose) if x)
    details = "\n".join(
        x
        for x in (
            note,
            f"Chat: {link}",
            "Asked for through the WhatsApp bot. To confirm: reply to the customer, then "
            "change the start of the title to ✅ Confirmed.",
        )
        if x
    )

    on_calendar, status = False, ""
    if calendar:
        try:
            others = calendar.save_visit(customer, start, title, details, args["is_change"], now)
            on_calendar = True
            status = "On the calendar, to confirm."
            if others:
                status += f" Other entries at that time: {others}."
        except CalendarError:
            status = "NOT on the calendar (error), please add it."

    change = "New time: " if args["is_change"] else ""
    summary = " ".join(
        x for x in (f"{change}{when}, {title}.", f"{note}." if note else "", status) if x
    )
    alerted = alert(summary, f"booking {start.isoformat()}")

    if alerted:
        return True, (
            f"Request saved for {when}. It is NOT confirmed yet. Staff have been notified and "
            "will confirm."
        )
    if on_calendar:
        return True, (
            f"Request saved for {when}. It is NOT confirmed yet. The staff alert did not go out, "
            "so don't say staff have been notified; say we'll get back to them to confirm."
        )
    return False, (
        "The request was NOT saved and staff were NOT notified. Apologise and ask the customer "
        "to message again a little later."
    )
