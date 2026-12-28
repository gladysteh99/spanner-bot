"""Visit requests with a fake Google Calendar (no network)."""

from datetime import datetime, timedelta

import pytest
import requests

from app import bot
from app.booking import MYT, check_time, date_context, request_visit
from app.gcal import PENDING, WorkshopCalendar, get_calendar
from tests.test_bot import CUSTOMER, STAFF, FakeClaude, _resp, _say, run  # noqa: F401

NOW = datetime(2026, 12, 25, 15, 0, tzinfo=MYT)  # a Friday
VISIT = {
    "date": "2026-12-26",
    "time": "13:00",
    "purpose": "inspection",
    "car": "Myvi",
    "note": "bumper dented",
    "is_change": False,
}


class FakeGoogle:
    """Just enough of the Calendar API: list, insert, patch, delete."""

    def __init__(self, broken=False):
        self.events, self.broken = {}, broken

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def request(self, method, url, timeout, params=None, json=None):
        r = requests.Response()
        r.status_code, r._content = 200, b"{}"
        if self.broken:
            r.status_code = 403
            return r
        event_id = url.split("/events")[1].strip("/")
        out = {}
        if method == "GET":
            out = {"items": [e for e in self.events.values() if self._matches(e, params)]}
        elif method == "POST":
            out = {**json, "id": f"e{len(self.events)}"}
            self.events[out["id"]] = out
        elif method == "PATCH":
            out = self.events[event_id] = {**self.events[event_id], **json}
        elif method == "DELETE":
            del self.events[event_id]
        r.json = lambda: out
        return r

    @staticmethod
    def _matches(event, params):
        if wanted := params.get("privateExtendedProperty"):
            return wanted == f"customer={event['extendedProperties']['private']['customer']}"
        start = datetime.fromisoformat(event["start"]["dateTime"])
        low, high = (datetime.fromisoformat(params[k]) for k in ("timeMin", "timeMax"))
        return low <= start < high


@pytest.fixture
def google(monkeypatch):
    fake = FakeGoogle()
    monkeypatch.setattr(WorkshopCalendar, "_session", lambda self: fake)
    return fake


def book(calendar, alerts, alert_ok=True, customer=CUSTOMER, **changes):
    def alert(summary, key):
        alerts.append((summary, key))
        return alert_ok

    return request_visit(
        {**VISIT, **changes},
        customer=customer,
        link=f"https://wa.me/{customer}",
        calendar=calendar,
        alert=alert,
        now=NOW,
    )


@pytest.mark.parametrize(
    ("date", "clock", "reason"),
    [
        ("2026-12-27", "13:00", "Sundays"),
        ("2026-12-26", "08:30", "9am to 6pm"),
        ("2026-12-26", "18:00", "9am to 6pm"),
        ("2026-12-25", "14:00", "passed"),
        ("2027-06-01", "13:00", "too far"),
        ("tomorrow", "1pm", "wasn't readable"),
    ],
)
def test_impossible_times_are_refused_without_bothering_staff(google, date, clock, reason):
    alerts = []
    ok, text = book(WorkshopCalendar("cal", "key"), alerts, date=date, time=clock)
    assert not ok and reason in text
    assert not alerts and not google.events


def test_collection_starts_at_10am():
    assert "from 10am" in check_time("2026-12-26", "09:30", NOW, "collect_car")[1]
    assert check_time("2026-12-26", "10:00", NOW, "collect_car")[0]
    assert check_time("2026-12-26", "09:30", NOW, "inspection")[0]


def test_opening_and_last_half_hour_are_allowed():
    assert check_time("2026-12-26", "09:00", NOW)[0] and check_time("2026-12-26", "17:30", NOW)[0]


def test_visit_is_pencilled_in_and_staff_alerted(google):
    alerts = []
    ok, text = book(WorkshopCalendar("cal", "key"), alerts)
    (event,) = google.events.values()
    assert event["summary"] == f"{PENDING} Myvi, inspection"
    assert event["start"]["dateTime"] == "2026-12-26T13:00:00+08:00"
    assert f"https://wa.me/{CUSTOMER}" in event["description"]
    assert ok and "NOT confirmed" in text and "Staff have been notified" in text
    assert "Saturday 26 December 2026, 1:00pm" in alerts[0][0]


def test_change_moves_the_pending_visit_but_never_a_confirmed_one(google):
    calendar, alerts = WorkshopCalendar("cal", "key"), []
    book(calendar, alerts)
    book(calendar, alerts, time="15:00", is_change=True)
    (event,) = google.events.values()
    assert event["start"]["dateTime"].startswith("2026-12-26T15:00")
    assert alerts[1][0].startswith("New time:") and alerts[0][1] != alerts[1][1]

    event["summary"] = "✅ Confirmed Myvi, inspection"
    book(calendar, alerts, time="16:00", is_change=True)
    assert len(google.events) == 2
    assert event["start"]["dateTime"].startswith("2026-12-26T15:00")


def test_same_request_twice_is_one_entry_and_other_customers_are_counted(google):
    calendar, alerts = WorkshopCalendar("cal", "key"), []
    book(calendar, alerts)
    book(calendar, alerts)
    assert len(google.events) == 1
    book(calendar, alerts, customer="60111111111")
    assert len(google.events) == 2
    assert "Other entries at that time: 1." in alerts[-1][0]


def test_calendar_failure_still_reaches_staff(google):
    google.broken = True
    alerts = []
    ok, text = book(WorkshopCalendar("cal", "key"), alerts)
    assert ok and "Staff have been notified" in text
    assert "NOT on the calendar" in alerts[0][0]
    ok, text = book(WorkshopCalendar("cal", "key"), alerts, alert_ok=False)
    assert not ok and "NOT saved" in text


def test_calendar_only_never_claims_staff_were_notified(google):
    ok, text = book(WorkshopCalendar("cal", "key"), [], alert_ok=False)
    assert ok and "don't say staff have been notified" in text


def test_missing_key_file_is_a_calendar_error_not_a_crash():
    alerts = []
    ok, _ = book(WorkshopCalendar("cal", "/no/such/key.json"), alerts)
    assert ok and "NOT on the calendar" in alerts[0][0]


def test_no_calendar_configured_means_alert_only():
    assert get_calendar("", "") is None
    alerts = []
    ok, _ = book(None, alerts)
    assert ok and "calendar" not in alerts[0][0]


def test_date_context_marks_tomorrow_and_sunday():
    text = date_context(NOW)
    assert "Friday 25 December 2026, 3:00pm" in text
    assert "2026-12-26 Saturday (tomorrow)" in text
    assert "2026-12-27 Sunday, closed" in text


def test_booking_through_the_webhook(run, google, monkeypatch):  # noqa: F811
    monkeypatch.setattr(bot, "get_calendar", lambda *_: WorkshopCalendar("cal", "key"))
    day = datetime.now(MYT) + timedelta(days=1)
    day += timedelta(days=day.weekday() == 6)
    args = {**VISIT, "date": f"{day:%Y-%m-%d}"}
    block = type("B", (), {"type": "tool_use", "id": "t1", "name": "book_appointment"})()
    block.input = args
    claude = FakeClaude(_resp([block], "tool_use"), _say("Noted."))
    sent = run(claude, "tomorrow 1pm can?")
    assert [to for to, _ in sent] == [STAFF, CUSTOMER]
    assert "booking:" in sent[0][1]["text"]["body"] and len(google.events) == 1
    assert [t["name"] for t in claude.calls[0]["tools"]] == ["handoff_to_human", "book_appointment"]
    assert "NOT confirmed" in claude.calls[1]["messages"][-1]["content"][0]["content"]
