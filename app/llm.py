"""Claude brain: picks a model per task, builds the cached system prompt, returns a reply.

Routing (see CLAUDE.md / build plan): Haiku 5.5 for FAQs and booking, Sonnet 5.5 for
photos and tricky chats, Opus 5.5 as fallback. Effort is "low" everywhere to start.
Route per task, not per message: prompt caches are per model.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import anthropic
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.booking import BOOKING_TOOL, date_context

log = logging.getLogger(__name__)

PROMPTS = Path(__file__).resolve().parents[1] / "prompts"

TASK_MODELS = {
    "faq": "claude-haiku-5-5",
    "booking": "claude-haiku-5-5",
    "photo": "claude-sonnet-5-5",
    "tricky": "claude-sonnet-5-5",
    "fallback": "claude-opus-5-5",
}

# USD per 1M tokens: (input, output, cache read). Cache writes cost ~1.25x input.
PRICES = {
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10),
    "claude-opus-5-5": (4.00, 20.00, 0.20),
}

# Sonnet/Opus 5.5 can decline (stop_reason "refusal"); server-side fallback re-runs the
# request on a suitable model instead. Haiku has no server-side fallback.
FALLBACK_BETA = "server-side-fallback-2026-07-01"
FALLBACK_MODELS = {"claude-sonnet-5-5", "claude-opus-5-5"}

HANDOFF_TEXT = (
    "Sorry, let me get a staff member to reply to you shortly. / "
    "Maaf, staf kami akan balas sebentar lagi. / 不好意思，我们的员工会尽快回复你。"
)

UNAVAILABLE_TEXT = (
    "Sorry, we can't reply right now. Please message us again in a little while. / "
    "Maaf, kami tidak dapat balas sekarang. Sila mesej semula sebentar lagi. / "
    "不好意思，我们暂时无法回复，请稍后再发信息给我们。"
)

HANDOFF_TOOL = {
    "name": "handoff_to_human",
    "description": (
        "Alert the workshop staff on their phones that this customer is waiting for a "
        "person. Use it whenever the customer needs something only staff can answer or do. "
        "The result says whether the alert was sent."
    ),
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {
            "category": {
                "type": "string",
                "enum": [
                    "vehicle_update",
                    "price_estimate",
                    "claim",
                    "booking",
                    "complaint",
                    "other",
                ],
            },
            "summary": {
                "type": "string",
                "description": (
                    "One short English sentence for staff: what the customer wants, with any "
                    "plate number, car model or claim details from anywhere in this chat. "
                    "Leave out what isn't known; don't mention that it is missing."
                ),
            },
        },
        "required": ["category", "summary"],
        "additionalProperties": False,
    },
}
ALERT_SENT = "Staff have been notified."
ALERT_NOT_SENT = (
    "The alert was NOT sent. Do not say staff have been notified. "
    "Apologise and ask the customer to message again a little later."
)
READY_SYSTEM = """You read a WhatsApp chat between a car repair workshop and a customer. The last
"staff" line was just sent by the workshop. Decide if it tells the customer that their car is
ready to collect now. "Done", "siap", "好了" or "yes" in answer to "is my car ready?" all count.
A future date ("ready on Friday"), a part of the job being done, or anything unclear does not.
Also give the customer's main language."""
READY_SCHEMA = {
    "type": "object",
    "properties": {
        "car_ready_now": {"type": "boolean"},
        "language": {"type": "string", "enum": ["en", "ms", "zh"]},
    },
    "required": ["car_ready_now", "language"],
    "additionalProperties": False,
}
MAX_ROUNDS = 3  # Claude calls per reply, counting tool rounds

# (category, summary) -> True only if staff were really alerted
HandoffHandler = Callable[[str, str], bool]
# book_appointment input -> (ok, what to tell Claude)
BookingHandler = Callable[[dict], tuple[bool, str]]


class LLMSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    anthropic_api_key: str


class LLMError(Exception):
    """Claude could not produce a reply (API error). Caller should send HANDOFF_TEXT."""


@dataclass
class Reply:
    text: str
    model: str
    stop_reason: str | None
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    handed_off: bool = False  # staff were alerted
    failed: bool = False  # no usable answer (refusal or empty)

    @property
    def cost_usd(self) -> float:
        inp, out, cached = PRICES.get(self.model, PRICES["claude-opus-5-5"])
        return (
            self.input_tokens * inp
            + self.output_tokens * out
            + self.cache_read_tokens * cached
            + self.cache_write_tokens * inp * 1.25
        ) / 1_000_000


def pick_model(task: str) -> str:
    return TASK_MODELS.get(task, TASK_MODELS["tricky"])


def _clean(markdown: str) -> str:
    """Drop editor comments and unanswered (TODO) FAQ entries, so placeholder text and
    example answers can never be stated to a customer as fact."""
    text = re.sub(r"<!--.*?-->", "", markdown, flags=re.DOTALL)
    entries = re.split(r"(?m)^(?=Q: )", text)
    return "".join(e for e in entries if not re.search(r"(?m)^A:\s*TODO", e)).strip()


def load_system_prompt() -> str:
    """System prompt + FAQ, in a fixed order so the prompt cache prefix stays stable."""
    system = (PROMPTS / "system.md").read_text(encoding="utf-8")
    faq = (PROMPTS / "faq.md").read_text(encoding="utf-8")
    return f"{_clean(system)}\n\n# Shop FAQ\n\n{_clean(faq)}"


class Brain:
    def __init__(self, client: anthropic.Anthropic | None = None, system_prompt: str | None = None):
        # The SDK waits up to 10 minutes by default; a customer shouldn't.
        self.client = client or anthropic.Anthropic(
            api_key=LLMSettings().anthropic_api_key, timeout=30, max_retries=1
        )
        self.system_prompt = system_prompt or load_system_prompt()

    def _create(self, params: dict):
        try:
            if params["model"] in FALLBACK_MODELS:
                return self.client.beta.messages.create(
                    **params, betas=[FALLBACK_BETA], fallbacks="default"
                )
            return self.client.messages.create(**params)
        except anthropic.APIError as e:
            log.error("claude call failed: %s", type(e).__name__)
            raise LLMError(type(e).__name__) from e

    def car_ready(self, transcript: str) -> str | None:
        """The customer's language if staff just said the car is ready to collect, else None."""
        resp = self._create(
            {
                "model": pick_model("faq"),
                "max_tokens": 1024,
                "system": READY_SYSTEM,
                "messages": [{"role": "user", "content": f"<chat>\n{transcript}\n</chat>"}],
                "output_config": {
                    "effort": "low",
                    "format": {"type": "json_schema", "schema": READY_SCHEMA},
                },
            }
        )
        verdict = json.loads("".join(b.text for b in resp.content if b.type == "text"))
        return verdict["language"] if verdict["car_ready_now"] else None

    def reply(
        self,
        history: list[dict],
        task: str = "faq",
        max_tokens: int = 2048,
        on_handoff: HandoffHandler | None = None,
        on_booking: BookingHandler | None = None,
    ) -> Reply:
        """history: [{"role": "user"|"assistant", "content": str}, ...], oldest first."""
        model = pick_model(task)
        messages = list(history)
        params = {
            "model": model,
            "max_tokens": max_tokens,
            "system": [
                {
                    "type": "text",
                    "text": self.system_prompt,
                    "cache_control": {"type": "ephemeral"},
                },
                # After the cached block, because it changes every minute.
                {"type": "text", "text": date_context()},
            ],
            "tools": [HANDOFF_TOOL, BOOKING_TOOL] if on_booking else [HANDOFF_TOOL],
            "output_config": {"effort": "low"},
        }
        used = dict.fromkeys(("input", "output", "cache_read", "cache_write"), 0)
        handed_off = False
        for round_no in range(1, MAX_ROUNDS + 1):
            # The last round must answer in words.
            extra = {"tool_choice": {"type": "none"}} if round_no == MAX_ROUNDS else {}
            resp = self._create({**params, **extra, "messages": messages})
            u = resp.usage
            used["input"] += u.input_tokens or 0
            used["output"] += u.output_tokens or 0
            used["cache_read"] += getattr(u, "cache_read_input_tokens", 0) or 0
            used["cache_write"] += getattr(u, "cache_creation_input_tokens", 0) or 0
            if resp.stop_reason != "tool_use":
                break

            results = []
            for block in resp.content:
                if block.type != "tool_use":
                    continue
                if block.name == BOOKING_TOOL["name"] and on_booking:
                    ok, content = on_booking(block.input)
                else:
                    ok = bool(
                        on_handoff and on_handoff(block.input["category"], block.input["summary"])
                    )
                    content = ALERT_SENT if ok else ALERT_NOT_SENT
                handed_off = handed_off or ok
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "is_error": not ok,
                        "content": content,
                    }
                )
            # Thinking and tool_use blocks go back unchanged.
            messages = [
                *messages,
                {"role": "assistant", "content": resp.content},
                {"role": "user", "content": results},
            ]

        text = "".join(b.text for b in resp.content if b.type == "text").strip()
        text = text.replace("您", "你")  # shop style; the prompt says so but it still slips
        failed = resp.stop_reason == "refusal" or not text
        return Reply(
            text=HANDOFF_TEXT if failed else text,
            model=getattr(resp, "model", model) or model,
            stop_reason=resp.stop_reason,
            input_tokens=used["input"],
            output_tokens=used["output"],
            cache_read_tokens=used["cache_read"],
            cache_write_tokens=used["cache_write"],
            handed_off=handed_off,
            failed=failed,
        )
