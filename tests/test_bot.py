"""Staff handoff, end to end through the webhook with fake Claude and fake Meta."""

import json
from types import SimpleNamespace as NS

import httpx
import pytest
import respx

from app import bot, main
from app.config import Settings, get_settings
from app.llm import HANDOFF_TEXT, UNAVAILABLE_TEXT, Brain
from app.whatsapp import extract_failed_statuses
from tests.conftest import TEST_SETTINGS
from tests.test_webhook import SEND_URL, sign, text_payload

CUSTOMER, STAFF = "60123456789", "60199999999"


def _resp(content, stop):
    usage = NS(input_tokens=10, output_tokens=5)
    return NS(content=content, stop_reason=stop, model="claude-haiku-5-5", usage=usage)


def _handoff(category="vehicle_update"):
    args = {"category": category, "summary": "Wants an update\non a Myvi."}
    return _resp([NS(type="tool_use", id="t1", name="handoff_to_human", input=args)], "tool_use")


def _say(text, stop="end_turn"):
    return _resp([NS(type="text", text=text)], stop)


class FakeClaude:
    def __init__(self, *responses):
        self.queue, self.calls = list(responses), []
        self.messages = self

    def create(self, **kw):
        self.calls.append(kw)
        return self.queue.pop(0)


@pytest.fixture
def run(client, monkeypatch):
    """run(claude, "message", ...) -> list of (to, message) sent through Meta."""

    def _run(claude, *texts, staff_ok=True, **overrides):
        update = {"bot_mode": "claude", "staff_whatsapp_numbers": STAFF, **overrides}
        settings = TEST_SETTINGS.model_copy(update=update)
        main.app.dependency_overrides[get_settings] = lambda: settings
        monkeypatch.setattr(bot, "get_brain", lambda: Brain(client=claude, system_prompt="SYS"))
        sent = []

        def meta(request):
            m = json.loads(request.content)
            sent.append((m["to"], m))
            return httpx.Response(200 if staff_ok or m["to"] != STAFF else 400, json={})

        with respx.mock:
            respx.post(SEND_URL).mock(side_effect=meta)
            for i, text in enumerate(texts):
                body = text_payload(msg_id=f"wamid.{i}", text=text)
                headers = {"X-Hub-Signature-256": sign(body)}
                assert client.post("/webhook", content=body, headers=headers).status_code == 200
        return sent

    return _run


def test_vehicle_update_alerts_staff_then_replies(run):
    claude = FakeClaude(_handoff(), _say("Staff have been notified, please wait ya."))
    sent = run(claude, "kereta saya dah siap?")
    assert [to for to, _ in sent] == [STAFF, CUSTOMER]
    alert = sent[0][1]["text"]["body"]
    assert "vehicle update: Wants an update on a Myvi." in alert
    assert f"https://wa.me/{CUSTOMER}" in alert
    result = claude.calls[1]["messages"][-1]["content"][0]
    assert result["content"] == "Staff have been notified." and result["is_error"] is False


@pytest.mark.parametrize("overrides", [{"staff_ok": False}, {"staff_whatsapp_numbers": ""}])
def test_claude_is_told_when_the_alert_was_not_sent(run, overrides):
    claude = FakeClaude(_handoff(), _say("Sorry, please message again later."))
    run(claude, "is my car ready?", **overrides)
    result = claude.calls[1]["messages"][-1]["content"][0]
    assert result["is_error"] is True and "NOT sent" in result["content"]


def test_repeat_question_does_not_alert_twice_and_history_is_kept(run):
    claude = FakeClaude(_handoff(), _say("Notified."), _handoff(), _say("Still waiting."))
    sent = run(claude, "car ready?", "hello? any update?")
    assert [to for to, _ in sent] == [STAFF, CUSTOMER, CUSTOMER]
    assert [m["role"] for m in claude.calls[2]["messages"]] == ["user", "assistant", "user"]


def test_new_kind_of_problem_alerts_again(run):
    claude = FakeClaude(_handoff(), _say("ok"), _handoff("complaint"), _say("sorry"))
    sent = run(claude, "car ready?", "this is terrible service")
    assert [to for to, _ in sent].count(STAFF) == 2


def test_template_is_used_when_configured(run):
    claude = FakeClaude(_handoff(), _say("Notified."))
    sent = run(claude, "car ready?", staff_alert_template="staff_alert")
    template = sent[0][1]["template"]
    params = [p["text"] for p in template["components"][0]["parameters"]]
    assert template["name"] == "staff_alert"
    assert params == ["vehicle update: Wants an update on a Myvi.", f"https://wa.me/{CUSTOMER}"]


@pytest.mark.parametrize(("staff_ok", "text"), [(True, HANDOFF_TEXT), (False, UNAVAILABLE_TEXT)])
def test_refusal_goes_to_staff_and_never_overclaims(run, staff_ok, text):
    sent = run(FakeClaude(_say("", stop="refusal")), "hi", staff_ok=staff_ok)
    assert sent[-1][0] == CUSTOMER and sent[-1][1]["text"]["body"] == text


def test_claude_crash_still_answers_the_customer(run):
    sent = run(FakeClaude(), "hi")  # empty queue raises
    assert [to for to, _ in sent] == [STAFF, CUSTOMER]
    assert sent[-1][1]["text"]["body"] == HANDOFF_TEXT


def test_last_round_must_answer_in_words(run):
    claude = FakeClaude(_handoff(), _handoff("claim"), _say("Notified."))
    run(claude, "car ready?")
    assert claude.calls[2]["tool_choice"] == {"type": "none"}


def test_blank_env_values_fall_back_to_safe_defaults(monkeypatch):
    monkeypatch.setenv("BOT_MODE", "")
    base = TEST_SETTINGS.model_dump(include={k for k in TEST_SETTINGS.model_fields_set})
    assert Settings(_env_file=None, **base).bot_mode == "echo"


def test_failed_delivery_codes_are_extracted():
    status = {"status": "failed", "errors": [{"code": 131047}]}
    payload = {"entry": [{"changes": [{"value": {"statuses": [status, {"status": "read"}]}}]}]}
    assert extract_failed_statuses(payload) == [131047]
