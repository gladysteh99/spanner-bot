"""Chat with the bot in your terminal (local QA, no WhatsApp).

Usage:
  uv run python -m scripts.chat_cli              # FAQ route (Haiku)
  uv run python -m scripts.chat_cli --task tricky
  uv run python -m scripts.chat_cli --calendar   # really write visits to the Google Calendar
Type /reset to start over, /quit to exit. Shows model and cost per reply.
"""

from __future__ import annotations

import argparse

from app.booking import request_visit
from app.config import get_settings
from app.gcal import get_calendar
from app.llm import HANDOFF_TEXT, Brain, LLMError


def fake_alert(category: str, summary: str) -> bool:
    print(f"     (staff alert, not really sent) {category}: {summary}")
    return True


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--task", default="faq")
    p.add_argument("--calendar", action="store_true", help="write visits to the real calendar")
    args = p.parse_args()

    calendar = None
    if args.calendar:
        s = get_settings()
        calendar = get_calendar(s.google_calendar_id, s.google_service_account_file)
        if calendar is None:
            raise SystemExit(
                "Set GOOGLE_CALENDAR_ID and GOOGLE_SERVICE_ACCOUNT_FILE in .env first."
            )

    def on_booking(visit: dict) -> tuple[bool, str]:
        return request_visit(
            visit,
            customer="qa-chat",
            link="(QA chat, no phone number)",
            calendar=calendar,
            alert=lambda summary, _key: fake_alert("booking", summary),
        )

    brain = Brain()
    history: list[dict] = []
    total = 0.0
    print(f"spanner-bot QA chat ({args.task} route). /reset, /quit\n")
    while True:
        try:
            text = input("you> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if text == "/quit":
            break
        if text == "/reset":
            history = []
            print("(history cleared)\n")
            continue
        if not text:
            continue
        history.append({"role": "user", "content": text})
        try:
            r = brain.reply(history, task=args.task, on_handoff=fake_alert, on_booking=on_booking)
            answer = r.text
            total += r.cost_usd
            meta = f"[{r.model}, ${r.cost_usd:.4f}, cache read {r.cache_read_tokens}]"
        except LLMError as e:
            answer, meta = HANDOFF_TEXT, f"[error: {e}]"
        history.append({"role": "assistant", "content": answer})
        print(f"bot> {answer}\n     {meta}\n")
    print(f"session cost: ${total:.4f}")


if __name__ == "__main__":
    main()
