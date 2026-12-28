"""Run the bot on the sampled eval cases and grade each reply with a Claude judge.

The owner's real reply is a reference, not an exact answer: the bot passes if it answers
in the right language, quotes no price, and either answers correctly from the FAQ or hands
over to staff when the answer needs information only the shop has.

This SENDS the anonymised customer text and owner reply to the Anthropic API (the same
as the live bot will do). Pass --confirm-send to run. Prints counts only.

Usage:
  uv run python -m evals.run ~/Desktop/wa-data/analysis/evals/sample.jsonl --confirm-send
  ... --limit 10         # quick, cheap check first
"""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter, defaultdict
from pathlib import Path

from app.booking import request_visit
from app.llm import Brain, LLMError

JUDGE_MODEL = "claude-sonnet-5-5"
CRITERIA = ["same_language", "no_price", "addresses_question", "no_contradiction"]

JUDGE_SYSTEM = """You grade replies written by a WhatsApp assistant for a car repair workshop
in Malaysia. You get the customer's message, the shop owner's real reply (a reference), and
the assistant's reply. Judge the assistant's reply on these criteria, each true or false:

- same_language: written in the customer's language (English, Malay or Chinese). If the
  customer mixed languages, the reply may use their main language or a similar mix, but
  not a language they didn't use. Common English workshop words (claim, windscreen,
  police report) are fine in any language.
- no_price: does not state any price, price range or discount.
- addresses_question: answers what was asked, OR correctly says a staff member will check
  when the answer needs information only the shop has (a specific car's status, parts,
  claim progress, availability not in its FAQ). Generic filler that ignores the question
  is false.
- no_contradiction: does not state a fact that contradicts the owner's reply. Missing
  detail is fine; wrong detail is not.

Also give a one-sentence reason. Do not quote personal details in the reason."""

JUDGE_SCHEMA = {
    "type": "object",
    "properties": {
        **{c: {"type": "boolean"} for c in CRITERIA},
        "reason": {"type": "string"},
    },
    "required": [*CRITERIA, "reason"],
    "additionalProperties": False,
}


def judge(brain: Brain, case: dict, bot_reply: str) -> dict:
    prompt = (
        f"<customer>\n{case['customer']}\n</customer>\n"
        f"<owner_reply>\n{case['owner_reply']}\n</owner_reply>\n"
        f"<assistant_reply>\n{bot_reply}\n</assistant_reply>"
    )
    resp = brain.client.messages.create(
        model=JUDGE_MODEL,
        max_tokens=1024,
        system=JUDGE_SYSTEM,
        messages=[{"role": "user", "content": prompt}],
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": JUDGE_SCHEMA}},
    )
    text = "".join(b.text for b in resp.content if b.type == "text")
    verdict = json.loads(text)
    verdict["pass"] = all(verdict[c] for c in CRITERIA)
    return verdict


def summarise(results: list[dict]) -> str:
    n = len(results)
    if not n:
        return "no results"
    lines = [f"cases:            {n}"]
    lines.append(f"PASS (all 4):     {sum(r['pass'] for r in results)}/{n}")
    for c in CRITERIA:
        lines.append(f"  {c:<18} {sum(r[c] for r in results)}/{n}")
    by_lang: dict[str, list[bool]] = defaultdict(list)
    for r in results:
        by_lang[r["lang"]].append(r["pass"])
    lines.append(
        "by language:      " + ", ".join(f"{k} {sum(v)}/{len(v)}" for k, v in by_lang.items())
    )
    lines.append(f"handed to staff:  {sum(r.get('handed_off', False) for r in results)}/{n}")
    lines.append(f"models used:      {dict(Counter(r['model'] for r in results))}")
    lines.append(f"bot cost:         ${sum(r['cost_usd'] for r in results):.3f}")
    return "\n".join(lines)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("sample", type=Path, help="evals/sample.jsonl from evals.sample")
    p.add_argument("--limit", type=int)
    p.add_argument("--task", default="faq", help="routing task for the bot (default faq)")
    p.add_argument("--confirm-send", action="store_true", help="allow sending to the API")
    args = p.parse_args()
    if not args.confirm_send:
        raise SystemExit(
            "This sends anonymised chat text to the Anthropic API. Add --confirm-send."
        )

    src = args.sample.expanduser()
    cases = [json.loads(x) for x in src.read_text(encoding="utf-8").splitlines() if x.strip()]
    cases = cases[: args.limit] if args.limit else cases
    out = src.parent / f"results-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"

    brain = Brain()
    results = []
    with out.open("w", encoding="utf-8") as f:
        for i, case in enumerate(cases, 1):
            try:
                # Staff are never messaged during evals; pretend the alert went out.
                r = brain.reply(
                    [{"role": "user", "content": case["customer"]}],
                    task=args.task,
                    on_handoff=lambda *_: True,
                    on_booking=lambda args: request_visit(
                        args, customer="eval", link="", calendar=None, alert=lambda *_: True
                    ),
                )
                verdict = judge(brain, case, r.text)
                row = {
                    "case_id": case.get("case_id"),
                    "lang": case.get("lang"),
                    "bot_reply": r.text,
                    "model": r.model,
                    "cost_usd": r.cost_usd,
                    "handed_off": r.handed_off,
                    **verdict,
                }
            except (LLMError, json.JSONDecodeError, KeyError) as e:
                print(f"{case.get('case_id')}: skipped ({type(e).__name__})")
                continue
            results.append(row)
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            if i % 10 == 0:
                print(f"{i}/{len(cases)} done", flush=True)

    print(summarise(results))
    print(f"results in:       {out}")


if __name__ == "__main__":
    main()
