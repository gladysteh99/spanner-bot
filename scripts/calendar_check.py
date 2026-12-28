"""Check the Google Calendar setup: adds a test entry for tomorrow, then deletes it.

Usage: uv run python -m scripts.calendar_check [--keep]
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta

from app.booking import MYT, when_label
from app.config import get_settings
from app.gcal import CalendarError, get_calendar

HINTS = {
    "status=404": "Wrong GOOGLE_CALENDAR_ID, or calendar not shared with the service account.",
    "status=403": "Share the calendar with 'Make changes to events', and enable the Calendar API.",
    "FileNotFoundError": "GOOGLE_SERVICE_ACCOUNT_FILE doesn't point to the key file.",
}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--keep", action="store_true", help="leave the test entry on the calendar")
    args = p.parse_args()

    s = get_settings()
    calendar = get_calendar(s.google_calendar_id, s.google_service_account_file)
    if calendar is None:
        raise SystemExit("Set GOOGLE_CALENDAR_ID and GOOGLE_SERVICE_ACCOUNT_FILE in .env first.")

    now = datetime.now(MYT)
    start = (now + timedelta(days=1)).replace(hour=11, minute=0, second=0, microsecond=0)
    who = "calendar-check"
    try:
        calendar.save_visit(who, start, "TEST, please ignore", "Setup check", False, now)
        print(f"added a test entry: {when_label(start)}")
        if not args.keep:
            for event in calendar.pending(who, now):
                calendar.delete(event["id"])
            print("deleted it again")
    except CalendarError as e:
        hint = next((h for k, h in HINTS.items() if k in str(e)), "")
        raise SystemExit(f"Calendar error: {e}. {hint}") from None
    print("Calendar setup works.")


if __name__ == "__main__":
    main()
