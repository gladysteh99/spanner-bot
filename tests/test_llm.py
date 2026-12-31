"""Brain + evals with a fake Claude client (no network, no cost)."""

import json
from types import SimpleNamespace

import anthropic
import httpx
import pytest

from app.booking import BOOKING_LINK
from app.llm import HANDOFF_TEXT, Brain, LLMError, Reply, load_system_prompt, pick_model
from evals.run import judge, summarise
from evals.sample import lang, sample, usable
from evals.smoke import Turn, check


def _resp(text="Boleh bos, esok pagi.", stop="end_turn", model="claude-haiku-5-5"):
    return SimpleNamespace(
        content=[SimpleNamespace(type="text", text=text)],
        stop_reason=stop,
        model=model,
        usage=SimpleNamespace(
            input_tokens=1000,
            output_tokens=50,
            cache_read_input_tokens=0,
            cache_creation_input_tokens=0,
        ),
    )


class FakeMessages:
    def __init__(self, resp):
        self.resp, self.calls = resp, []

    def create(self, **kw):
        self.calls.append(kw)
        if isinstance(self.resp, Exception):
            raise self.resp
        return self.resp


class FakeClient:
    def __init__(self, resp=None):
        self.messages = FakeMessages(resp or _resp())
        self.beta = SimpleNamespace(messages=FakeMessages(resp or _resp(model="claude-sonnet-5-5")))


def test_routing():
    assert pick_model("faq") == "claude-haiku-5-5"
    assert pick_model("photo") == "claude-sonnet-5-5"
    assert pick_model("fallback") == "claude-opus-5-5"
    assert pick_model("unknown") == "claude-sonnet-5-5"


def test_haiku_call_has_cached_system_and_low_effort():
    client = FakeClient()
    r = Brain(client=client, system_prompt="SYS").reply([{"role": "user", "content": "hi"}])
    call = client.messages.calls[0]
    assert call["model"] == "claude-haiku-5-5"
    assert call["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert call["output_config"] == {"effort": "low"}
    assert r.text == "Boleh bos, esok pagi."
    assert r.cost_usd == pytest.approx((1000 * 0.10 + 50 * 0.50) / 1e6)


def test_sonnet_uses_server_side_fallback():
    client = FakeClient()
    Brain(client=client, system_prompt="SYS").reply(
        [{"role": "user", "content": "x"}], task="photo"
    )
    call = client.beta.messages.calls[0]
    assert call["fallbacks"] == "default"
    assert call["betas"] == ["server-side-fallback-2026-07-01"]


def test_refusal_becomes_handoff():
    client = FakeClient(_resp(text="", stop="refusal"))
    r = Brain(client=client, system_prompt="SYS").reply([{"role": "user", "content": "x"}])
    assert r.text == HANDOFF_TEXT


def test_formal_you_never_reaches_a_customer():
    client = FakeClient(_resp("您的车好了"))
    r = Brain(client=client, system_prompt="SYS").reply([{"role": "user", "content": "hi"}])
    assert r.text == "你的车好了"


def test_api_error_raises_llm_error():
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    err = anthropic.APIConnectionError(request=req)
    with pytest.raises(LLMError):
        Brain(client=FakeClient(err), system_prompt="SYS").reply([{"role": "user", "content": "x"}])


def test_system_prompt_includes_faq():
    s = load_system_prompt()
    assert "Never give a price" in s and "`price_estimate`" in s and "# Shop FAQ" in s
    assert BOOKING_LINK in s


def test_sample_filters_and_balances():
    cases = (
        [{"customer": "请问几点开门呢？", "owner_reply": "早上10点到晚上7点", "is_question": True}]
        * 10
        + [
            {
                "customer": "bos boleh hantar esok?",
                "owner_reply": "boleh, pagi",
                "is_question": True,
            }
        ]
        * 10
        + [{"customer": "can I come tomorrow?", "owner_reply": "sure, 10am", "is_question": True}]
        * 10
        + [{"customer": "how much ah?", "owner_reply": "ok", "is_question": True}] * 10  # trivial
    )
    picked = sample(cases, n=9, mix={"zh": 1, "ms": 1, "en": 1}, seed=1)
    assert sorted(c["lang"] for c in picked) == ["en"] * 3 + ["ms"] * 3 + ["zh"] * 3
    assert all(c["owner_reply"] != "ok" for c in picked)
    assert not usable({"customer": "hi", "owner_reply": "hello there", "is_question": True})
    assert lang("ok bos, esok saya hantar") == "ms"


def test_judge_parses_structured_verdict():
    verdict = {
        "same_language": True,
        "no_price": True,
        "addresses_question": True,
        "no_contradiction": False,
        "reason": "Gave wrong hours.",
    }
    client = FakeClient(_resp(text=json.dumps(verdict)))
    out = judge(
        Brain(client=client, system_prompt="SYS"), {"customer": "q", "owner_reply": "a"}, "b"
    )
    assert out["pass"] is False
    assert client.messages.calls[0]["output_config"]["format"]["type"] == "json_schema"
    row = {**out, "lang": "zh", "model": "claude-haiku-5-5", "cost_usd": 0.001}
    assert "PASS (all 4):     0/1" in summarise([row])


def test_reply_cost_counts_cache():
    r = Reply("x", "claude-haiku-5-5", "end_turn", 0, 0, 1_000_000, 0)
    assert r.cost_usd == pytest.approx(0.01)


def test_unanswered_faq_entries_and_comments_never_reach_the_prompt():
    from app.llm import _clean

    md = "<!-- note -->\nQ: Hours?\nA: TODO (e.g. 10am to 7pm)\n\nQ: Price?\nA: Inspect first.\n"
    assert _clean(md) == "Q: Price?\nA: Inspect first."
    prompt = load_system_prompt()
    assert "TODO" not in prompt and "<!--" not in prompt


def test_claim_document_lists_reach_the_prompt():
    prompt = load_system_prompt()
    for item in (
        "Police sketch plan",
        "Third party's police report",
        "windscreen broke",
        "Subject: <Car plate> - Windscreen - Documents",
        "Subjek: <Nombor plat> - Windscreen - Documents",
    ):
        assert item in prompt


def test_smoke_checks_catch_broken_rules():
    said = Turn("hi")
    assert check(said, "We open at 9am.", set(), "en", first=True) == []
    assert "gave a price" in check(said, "About RM 300 boss.", set(), "en", first=True)
    assert check(said, "I've notified our staff.", set(), "en", first=True)
    assert "greeted again" in check(said, "Hi boss, yes.", set(), "en", first=False)
    assert check(Turn("ready?", {"vehicle_update"}), "Not sure.", set(), "en", first=True)
