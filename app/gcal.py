"""Writes visit requests to the shop's shared Google Calendar.

Access is a service account the calendar is shared with ("Make changes to events"). New
visits are pencilled in as "to confirm"; staff confirm by renaming the entry, after which
the bot never touches it again.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

import requests
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import AuthorizedSession
from google.oauth2.service_account import Credentials

log = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/calendar.events"]
API = "https://www.googleapis.com/calendar/v3/calendars"
TIME_ZONE = "Asia/Kuala_Lumpur"
PENDING = "⏳ To confirm:"
VISIT_LENGTH = timedelta(minutes=30)  # placeholder until the shop sets inspection length


class CalendarError(Exception):
    """The calendar could not be read or written."""


class WorkshopCalendar:
    def __init__(self, calendar_id: str, key_file: str):
        self.url = f"{API}/{quote(calendar_id, safe='')}/events"
        self.key_file = key_file
        self._creds: Credentials | None = None

    def _session(self) -> requests.Session:
        if self._creds is None:
            path = Path(self.key_file).expanduser()
            self._creds = Credentials.from_service_account_file(str(path), scopes=SCOPES)
        return AuthorizedSession(self._creds)

    def _call(self, method: str, event_id: str = "", **kw) -> dict:
        try:
            with self._session() as session:
                url = f"{self.url}/{event_id}" if event_id else self.url
                r = session.request(method, url, timeout=10, **kw)
                r.raise_for_status()
                return r.json() if r.content else {}
        except (requests.RequestException, GoogleAuthError, OSError, ValueError) as e:
            status = getattr(getattr(e, "response", None), "status_code", None)
            # Type and status only: the message could carry the calendar id or key path.
            log.error("calendar call failed: %s status=%s", type(e).__name__, status)
            raise CalendarError(f"{type(e).__name__} status={status}") from e

    def _events(self, **params) -> list[dict]:
        found = self._call("GET", params={"singleEvents": "true", "maxResults": 100, **params})
        return found.get("items", [])

    def pending(self, customer: str, now: datetime) -> list[dict]:
        """This customer's upcoming visits that staff haven't confirmed yet."""
        events = self._events(
            privateExtendedProperty=f"customer={customer}",
            timeMin=now.isoformat(),
            orderBy="startTime",
        )
        return [e for e in events if e.get("summary", "").startswith(PENDING)]

    def save_visit(
        self,
        customer: str,
        start: datetime,
        title: str,
        details: str,
        is_change: bool,
        now: datetime,
    ) -> int:
        """Pencil in a visit, or move this customer's unconfirmed one. Returns how many other
        entries overlap it, so staff can spot a busy time."""
        end = start + VISIT_LENGTH
        mine = self.pending(customer, now)
        same_time = [e for e in mine if _starts_at(e, start)]
        existing = (same_time or (mine if is_change else []))[:1]

        body = {
            "summary": f"{PENDING} {title}",
            "description": details,
            "start": {"dateTime": start.isoformat(), "timeZone": TIME_ZONE},
            "end": {"dateTime": end.isoformat(), "timeZone": TIME_ZONE},
            "extendedProperties": {"private": {"customer": customer}},
        }
        if existing:
            saved = self._call("PATCH", existing[0]["id"], json=body)
        else:
            saved = self._call("POST", json=body)

        try:
            around = self._events(timeMin=start.isoformat(), timeMax=end.isoformat())
        except CalendarError:
            return 0  # the visit is saved; the count is only a hint
        return sum(e.get("id") != saved.get("id") for e in around)

    def delete(self, event_id: str) -> None:
        self._call("DELETE", event_id)


def _starts_at(event: dict, start: datetime) -> bool:
    value = event.get("start", {}).get("dateTime")
    return bool(value) and datetime.fromisoformat(value) == start


@lru_cache
def get_calendar(calendar_id: str, key_file: str) -> WorkshopCalendar | None:
    """None when no calendar is set up; visits then reach staff as alerts only."""
    return WorkshopCalendar(calendar_id, key_file) if calendar_id and key_file else None
