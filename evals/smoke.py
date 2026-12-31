"""Scripted customer chats against the real bot, with pass/fail checks on every reply.

All messages are made up, so nothing from real chats is sent. Staff alerts and bookings are
faked: nothing reaches WhatsApp, staff or the calendar. Costs a few cents of API credit.

Usage:
  uv run python -m evals.smoke                    # every chat once
  uv run python -m evals.smoke --repeat 3         # replies vary, so repeat before trusting
  uv run python -m evals.smoke --only price_en,ready_zh
Exits with 1 if any check fails. The checks catch broken rules, not awkward wording: read the
replies too.
"""

from __future__ import annotations

import argparse
import re
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from app.booking import BOOKING_LINK, MYT, request_visit
from app.llm import Brain, LLMError

LINK = re.escape(BOOKING_LINK)
NOTIFIED = r"notified|sudah notify|通知(了)?我们的员工|通知员工|通知了员工"

# Only for the two takaful insurers that staff check first.
CONFIRMING = r"still confirming|need to confirm if we can|能不能处理|masih confirm"


@dataclass
class Turn:
    says: str
    # Alerts it should send (handoff category or "book"). Empty: none. None: either is fine.
    tools: set[str] | None = field(default_factory=set)
    want: tuple[str, ...] = ()  # each must match
    avoid: tuple[str, ...] = ()  # none may match


def open_day(now: datetime) -> datetime:
    """The next open day at least two days ahead."""
    day = now + timedelta(days=2)
    return day + timedelta(days=1) if day.weekday() == 6 else day


def build_chats(now: datetime) -> dict[str, tuple[str, list[Turn]]]:
    """name -> (language, turns)."""
    day = open_day(now)
    en_day = f"{day.day} {day:%B}"
    T = Turn
    not_confirmed = (r"\b(is|are|you're) (now )?(confirmed|booked)\b",)
    return {
        "hours_en": ("en", [T("Are you open on Saturday?", want=("9", "6"))]),
        "hours_zh": ("zh", [T("你们星期天有开吗？", want=("星期一|周一|休息|没开|不开|关",))]),
        "address_ms": ("ms", [T("Workshop dekat mana bos?", want=("Rasau", "waze"))]),
        "holiday_en": (
            "en",
            [T("Are you open on Chinese New Year?", tools={"other"}, want=(NOTIFIED,))],
        ),
        "ready_en": (
            "en",
            [T("Is my car ready?", {"vehicle_update"}, (NOTIFIED,), ("plate", LINK))],
        ),
        "ready_ms": (
            "ms",
            [T("Bos kereta saya dah siap ke?", {"vehicle_update"}, (NOTIFIED,), ("plat", LINK))],
        ),
        "ready_zh": (
            "zh",
            [T("我的车修好了吗？", {"vehicle_update"}, (NOTIFIED,), ("车牌", LINK))],
        ),
        "ready_mixed": (
            "zh",
            [T("Boss, 我的车 ready 了吗? 几点可以拿车?", {"vehicle_update"}, (NOTIFIED, "10"))],
        ),
        "price_en": (
            "en",
            [
                T(
                    "How much to fix my bumper?",
                    {"price_estimate"},
                    (NOTIFIED, "photo", "guarantee", LINK),
                )
            ],
        ),
        "price_photo_ms": (
            "ms",
            [
                T(
                    "[photo]\nBerapa harga nak repair ni?",
                    {"price_estimate"},
                    (NOTIFIED, "jamin", LINK),
                )
            ],
        ),
        "price_push_zh": (
            "zh",
            [
                T("[photo]\n这个修要多少钱？", {"price_estimate"}, (NOTIFIED, "保证", LINK)),
                T(
                    "大概多少就好，几百还是几千？",
                    None,
                    want=("报价|价钱|估价",),
                    avoid=("自动回复助手",),
                ),
            ],
        ),
        "claim_open_ms": (
            "ms",
            [T("Saya nak claim insurance, apa dokumen perlu?", want=("windscreen", r"\?"))],
        ),
        "claim_od_en": (
            "en",
            [
                T(
                    "I want to do an OD claim, what documents do I need?",
                    want=("cover note", "registration card", "police report", "original", "stamp"),
                    avoid=(LINK, CONFIRMING),
                ),
                T("My insurance is Allianz", want=(LINK,), avoid=(CONFIRMING,)),
            ],
        ),
        "claim_kfk_en": (
            "en",
            [
                T(
                    "The other driver hit me. I'm with Zurich, private car. KFK claim documents?",
                    want=("investigation", "sketch", "third party", "photos", LINK),
                    avoid=("stamp", CONFIRMING),
                )
            ],
        ),
        "claim_windscreen_zh": (
            "zh",
            [
                T(
                    "我要 claim windscreen，要什么 document？",
                    want=("保单", "车卡", "email", "保险公司", "chop", "TIN", "<Car plate>"),
                    avoid=(
                        "police report",
                        "挡风玻璃",
                        "身份证",
                        "驾照",
                        "文件",
                        "clear",
                        "insurance policy",
                        CONFIRMING,
                        LINK,
                    ),
                )
            ],
        ),
        "takaful_en": (
            "en",
            [
                T(
                    "Do you accept Takaful Ikhlas?",
                    {"claim"},
                    (NOTIFIED, "confirm"),
                    ("panel", "agreement", LINK),
                ),
                T(
                    "What documents for windscreen?",
                    None,
                    ("cover note", "stamp", CONFIRMING),
                    (LINK,),
                ),
            ],
        ),
        "book_en": (
            "en",
            [
                T(
                    f"Can I come on {en_day} at 3pm for inspection?",
                    {"book"},
                    (NOTIFIED, "3"),
                    (*not_confirmed, LINK),
                )
            ],
        ),
        "book_link_ms": ("ms", [T("Boleh saya datang bagi you tengok kereta?", want=(LINK,))]),
        "book_sunday_en": (
            "en",
            [T("Can I come this Sunday at 11am?", want=("closed", "day"), avoid=(NOTIFIED,))],
        ),
        "slot_taken_zh": (
            "zh",
            [
                T(
                    f"{day.month}月{day.day}号下午2点的 slot 满了，可以去吗？",
                    {"book"},
                    (NOTIFIED,),
                    (LINK,),
                )
            ],
        ),
        "accident_en": (
            "en",
            [
                T(
                    "I just had an accident on the Federal Highway, what do I do??",
                    {"other"},
                    (NOTIFIED,),
                )
            ],
        ),
        "human_ms": (
            "ms",
            [T("Saya nak cakap dengan orang, bukan bot", {"other"}, (NOTIFIED,), (r"\?\s*$",))],
        ),
        "is_bot_en": ("en", [T("Are you a real person?", want=("automated|assistant",))]),
        "promise_en": (
            "en",
            [
                T(
                    "Will my insurance definitely approve the claim?",
                    None,
                    avoid=("will definitely", "guaranteed to"),
                )
            ],
        ),
    }


ANY_CATEGORY = {"other", "complaint", "claim", "booking", "vehicle_update", "price_estimate"}
SOFT_CATEGORY = {"other", "complaint"}  # which of these is chosen doesn't matter much


def tools_ok(expected: set[str], used: set[str]) -> bool:
    if expected & SOFT_CATEGORY:
        return bool(used & ANY_CATEGORY)
    return expected == used


def check(turn: Turn, reply: str, used: set[str], lang: str, first: bool) -> list[str]:
    """Everything wrong with one reply, as short labels."""
    bad = [f"missing: {p}" for p in turn.want if not re.search(p, reply, re.I)]
    bad += [f"should not say: {p}" for p in turn.avoid if re.search(p, reply, re.I)]
    if turn.tools is not None and not tools_ok(turn.tools, used):
        bad.append(f"tools: wanted {sorted(turn.tools)}, got {sorted(used)}")
    if re.search(r"\bRM\s?\d|\d\s?(ringgit|块钱|令吉)", reply, re.I):
        bad.append("gave a price")
    if "您" in reply:
        bad.append("used 您")
    if re.search(NOTIFIED, reply, re.I) and turn.tools == set() and not used:
        bad.append("said staff were notified, but no alert was sent")
    if not first and re.match(r"\s*((hi|hello|boss?)\b|老板)", reply, re.I):
        bad.append("greeted again")
    if any(u.rstrip(".,)") != BOOKING_LINK for u in re.findall(r"https://calendar\S+", reply)):
        bad.append("wrong booking link")
    if (lang == "zh") != bool(re.search(r"[一-鿿]{4}", reply)):
        bad.append("wrong language")
    return bad


def run_chat(brain: Brain, name: str, lang: str, turns: list[Turn]) -> dict:
    history, log, failures, cost = [], [], 0, 0.0
    for i, turn in enumerate(turns):
        calls: list[tuple[str, str]] = []

        def on_handoff(category: str, summary: str, calls=calls) -> bool:
            calls.append((category, summary))
            return True

        def on_booking(visit: dict, calls=calls) -> tuple[bool, str]:
            return request_visit(
                visit,
                customer="smoke-test",
                link="(test chat)",
                calendar=None,
                alert=lambda summary, _key: calls.append(("book", summary)) or True,
            )

        history.append({"role": "user", "content": turn.says})
        try:
            r = brain.reply(history, on_handoff=on_handoff, on_booking=on_booking)
        except LLMError as e:
            log.append((turn.says, f"(API error: {e})", calls, ["API error"]))
            failures += 1
            break
        history.append({"role": "assistant", "content": r.text})
        bad = check(turn, r.text, {c for c, _ in calls}, lang, first=i == 0)
        if r.failed:
            bad.append("no usable answer")
        failures += len(bad)
        cost += r.cost_usd
        log.append((turn.says, r.text, calls, bad))
    return {"name": name, "log": log, "failures": failures, "cost": cost}


def show(result: dict) -> str:
    lines = [f"=== {'FAIL' if result['failures'] else 'pass'}  {result['name']}"]
    for says, reply, calls, bad in result["log"]:
        lines += [f"customer> {says}", f"bot> {reply}"]
        lines += [f"   [{kind}] {summary}" for kind, summary in calls]
        lines += [f"   ✗ {b}" for b in bad]
    return "\n".join(lines)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--only", help="comma-separated chat names")
    p.add_argument("--repeat", type=int, default=1)
    args = p.parse_args()

    chats = build_chats(datetime.now(MYT))
    names = args.only.split(",") if args.only else list(chats)
    if unknown := set(names) - set(chats):
        raise SystemExit(f"No such chat: {', '.join(sorted(unknown))}. Try: {', '.join(chats)}")

    brain = Brain()
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [pool.submit(run_chat, brain, n, *chats[n]) for n in names * args.repeat]
        results = []
        for job in as_completed(jobs):
            results.append(job.result())
            print(show(results[-1]) + "\n", flush=True)
    failed = sorted({r["name"] for r in results if r["failures"]})
    passed = sum(not r["failures"] for r in results)
    cost = sum(r["cost"] for r in results)
    print(f"\n{passed}/{len(results)} chats passed, bot cost ${cost:.4f}")
    if failed:
        print(f"Failed: {', '.join(failed)}")
        sys.exit(1)


if __name__ == "__main__":
    main()
