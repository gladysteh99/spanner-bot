"""Staff page, its API and the saved chats, with fake Claude and fake Meta."""

import json
import time

import httpx
import pytest
import respx
from sqlalchemy.exc import OperationalError

from app import bot, main
from app.booking import READY_TEXT
from app.config import get_settings
from app.llm import Brain
from app.store import FOREVER, STAFF_TAG, Store, _db_url, get_store
from tests.conftest import TEST_SETTINGS
from tests.test_bot import CUSTOMER, STAFF, FakeClaude, _handoff, _say
from tests.test_webhook import SEND_URL, _payload, sign, text_payload

PASSWORD = "correct horse battery"


def _verdict(ready, language="en"):
    return _say(json.dumps({"car_ready_now": ready, "language": language}))


class Shop:
    """The whole app, with everything sent through Meta collected in `sent`."""

    def __init__(self, client, claude, settings):
        self.client, self.claude, self.settings = client, claude, settings
        self.store = get_store(settings.database_url)
        self.sent, self.meta_ok, self.count = [], True, 0

    def meta(self, request):
        m = json.loads(request.content)
        self.sent.append((m["to"], m["text"]["body"]))
        if not self.meta_ok:
            return httpx.Response(400, json={})
        return httpx.Response(200, json={"messages": [{"id": f"wamid.out{len(self.sent)}"}]})

    def post(self, body: bytes):
        return self.client.post(
            "/webhook", content=body, headers={"X-Hub-Signature-256": sign(body)}
        )

    def customer_says(self, text):
        self.count += 1
        return self.post(text_payload(msg_id=f"wamid.in{self.count}", text=text))

    def login(self, name="Mei", password=PASSWORD):
        return self.client.post("/api/login", json={"name": name, "password": password})

    def staff_says(self, text, chat_id=1):
        return self.client.post(f"/api/chats/{chat_id}/messages", json={"text": text})

    @property
    def to_customer(self):
        return [text for to, text in self.sent if to == CUSTOMER]


@pytest.fixture
def shop(client, monkeypatch):
    settings = TEST_SETTINGS.model_copy(
        update={
            "bot_mode": "claude",
            "staff_whatsapp_numbers": STAFF,
            "staff_logins": f"mei:{PASSWORD}, ali:another long password",
            "render_external_url": "https://shop.example",
        }
    )
    main.app.dependency_overrides[get_settings] = lambda: settings
    claude = FakeClaude()
    monkeypatch.setattr(bot, "get_brain", lambda: Brain(client=claude, system_prompt="SYS"))
    shop = Shop(client, claude, settings)
    with respx.mock:
        respx.post(SEND_URL).mock(side_effect=shop.meta)
        yield shop


# ---------------------------------------------------------------- login


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/me"),
        ("GET", "/api/chats"),
        ("GET", "/api/chats/1"),
        ("POST", "/api/chats/1/messages"),
        ("POST", "/api/chats/1/bot"),
        ("POST", "/api/chats/1/done"),
    ],
)
def test_nothing_is_readable_without_login(shop, method, path):
    shop.store.add_incoming("w1", CUSTOMER, "Tan", "text", "hi")
    body = {"text": "x", "on": True} if method == "POST" else None
    assert shop.client.request(method, path, json=body).status_code == 401
    assert not shop.sent


def test_login_sets_a_locked_down_cookie(shop):
    r = shop.client.post(
        "/api/login",
        json={"name": " MEI ", "password": PASSWORD},
        headers={"X-Forwarded-Proto": "https"},
    )
    cookie = r.headers["set-cookie"].lower()
    assert r.json() == {"name": "mei"}
    assert all(flag in cookie for flag in ("httponly", "secure", "samesite=strict"))
    assert PASSWORD not in cookie


def test_wrong_logins_are_refused_then_slowed_down(shop):
    assert shop.login("nobody", "").status_code == 401
    assert [shop.login(password="wrong").status_code for _ in range(10)] == [401] * 9 + [429]
    assert shop.login().status_code == 429


def test_forged_expired_and_old_password_cookies_fail(shop):
    from app.staff_api import COOKIE, _sign

    later, past = int(time.time()) + 999, int(time.time()) - 1
    good = _sign(shop.settings, "mei", PASSWORD, later)
    bad = [
        "",
        "mei",
        f"mei|{later}|forged",
        f"ali|{later}|{good}",
        f"mei|{later + 1}|{good}",
        f"mei|{past}|{_sign(shop.settings, 'mei', PASSWORD, past)}",
        f"mei|{later}|{_sign(shop.settings, 'mei', 'the old password', later)}",
    ]
    for value in bad:
        headers = {"Cookie": f'{COOKIE}="{value}"'}
        assert shop.client.get("/api/me", headers=headers).status_code == 401, value
    ok = {"Cookie": f'{COOKIE}="mei|{later}|{good}"'}
    assert shop.client.get("/api/me", headers=ok).status_code == 200


def test_short_passwords_do_not_count_and_no_logins_means_no_page(shop):
    assert shop.client.get("/staff").status_code == 200
    shop.settings.staff_logins = "mei:short"
    assert shop.client.get("/staff").status_code == 404
    assert shop.login(password="short").status_code == 401


def test_page_files_load_and_nothing_else_does(shop):
    r = shop.client.get("/staff")
    assert (
        "Workshop chats" in r.text and "default-src 'self'" in r.headers["content-security-policy"]
    )
    assert shop.client.get("/staff/staff.js").status_code == 200
    assert shop.client.get("/staff/staff.css").status_code == 200
    assert shop.client.get("/staff/..%2Fconfig.py").status_code == 404


# ---------------------------------------------------------------- reading


def test_every_chat_is_listed_with_the_ones_needing_a_person_first(shop):
    shop.store.add_incoming("a", "60111", "Tan", "text", "hi")
    shop.store.add_incoming("b", "60222", "Lim", "image", "[photo] my bumper")
    shop.store.add_incoming("c", "60333", "", "text", "newest")
    shop.login()
    chats = shop.client.get("/api/chats").json()
    assert [(c["phone"], c["needs_reply"]) for c in chats] == [
        ("60222", True),
        ("60333", False),
        ("60111", False),
    ]
    assert chats[0]["last"]["text"] == "[photo] my bumper"


def test_customer_and_bot_messages_are_both_saved(shop):
    shop.claude.queue = [_say("9am to 6pm")]
    shop.customer_says("what time you open?")
    shop.login()
    chat = shop.client.get("/api/chats/1").json()
    assert [(m["sender"], m["text"]) for m in chat["messages"]] == [
        ("customer", "what time you open?"),
        ("bot", "9am to 6pm"),
    ]
    assert chat["bot_on"] and chat["can_reply"]
    assert shop.client.get("/api/chats/99").status_code == 404


def test_photos_reach_staff_but_not_the_bot(shop):
    message = {"id": "w1", "from": CUSTOMER, "type": "image", "image": {"caption": "see this"}}
    contacts = [{"wa_id": CUSTOMER, "profile": {"name": "Tan"}}]
    assert shop.post(_payload(message, contacts)).status_code == 200
    ((chat, last),) = shop.store.chats()
    assert (chat.name, chat.needs_reply, last.body) == ("Tan", True, "[photo] see this")
    assert not shop.sent and not shop.claude.calls


def test_alert_links_to_the_chat_on_the_staff_page(shop):
    shop.claude.queue = [_handoff(), _say("Notified.")]
    shop.customer_says("my car ready?")
    assert "https://shop.example/staff#1" in shop.sent[0][1]
    assert shop.store.chat(1).needs_reply


# ---------------------------------------------------------------- replying


def test_staff_reply_goes_out_as_typed_and_quiets_the_bot(shop):
    shop.claude.queue = [_handoff(), _say("Notified."), _verdict(False)]
    shop.customer_says("my car ready?")
    shop.login()
    assert shop.staff_says("waiting for part, Friday").json()["staff_name"] == "mei"
    assert shop.to_customer == ["Notified.", "waiting for part, Friday"]
    chat = shop.store.chat(1)
    assert not chat.needs_reply and chat.paused_until > time.time() + 29 * 60

    calls = len(shop.claude.calls)
    shop.customer_says("ok thanks")
    assert len(shop.claude.calls) == calls and shop.store.chat(1).needs_reply


def test_car_is_done_sends_the_collection_link_once_in_their_language(shop):
    shop.claude.queue = [_handoff(), _say("Dah notify."), _verdict(True, "ms")]
    shop.customer_says("kereta saya siap?")
    shop.login()
    shop.staff_says("yes, car is done")
    assert shop.to_customer[-2:] == ["yes, car is done", READY_TEXT["ms"]]
    assert "staff: yes, car is done" in shop.claude.calls[-1]["messages"][0]["content"]
    shop.staff_says("car is ready ya")  # no second link; the queue is empty, so no Claude call
    assert shop.to_customer[-1] == "car is ready ya"


def test_ready_check_failing_never_breaks_the_staff_reply(shop):
    shop.store.add_incoming("w1", CUSTOMER, "", "text", "ready?")
    shop.login()
    assert shop.staff_says("done").status_code == 200  # empty queue makes Claude fail
    assert shop.to_customer == ["done"]


def test_no_reply_after_24_hours_and_failures_are_shown(shop):
    shop.store.add_incoming("w1", CUSTOMER, "", "text", "hi")
    shop.login()
    shop.meta_ok = False
    assert shop.staff_says("hello").status_code == 502
    assert shop.store.messages(1)[-1].status == "failed"
    shop.store.update_chat(1, last_customer_at=time.time() - 25 * 3600)
    r = shop.staff_says("hello")
    assert r.status_code == 409 and "24 hours" in r.json()["detail"]
    assert shop.staff_says("   ").status_code == 422
    assert len(shop.sent) == 1


def test_bot_can_be_switched_off_and_on(shop):
    shop.store.add_incoming("w0", CUSTOMER, "", "text", "hi")
    shop.login()
    assert shop.client.post("/api/chats/1/bot", json={"on": False}).json()["bot_on"] is False
    shop.customer_says("hello?")
    assert not shop.sent and shop.store.chat(1).paused_until == FOREVER
    assert shop.client.post("/api/chats/1/done").json()["needs_reply"] is False

    shop.client.post("/api/chats/1/bot", json={"on": True})
    shop.claude.queue = [_say("Hi boss")]
    shop.customer_says("anyone?")
    # Everything unanswered goes to Claude together.
    assert shop.claude.calls[0]["messages"] == [{"role": "user", "content": "hi\nhello?\nanyone?"}]
    assert shop.to_customer == ["Hi boss"]


def test_bot_stays_out_if_staff_take_over_while_it_is_thinking(shop):
    class Slow(FakeClaude):
        def create(self, **kw):
            shop.store.update_chat(1, paused_until=time.time() + 60)
            return super().create(**kw)

    slow = Slow(_say("too late"))
    shop.claude.messages = slow
    shop.customer_says("hi")
    assert slow.calls and not shop.sent


# ---------------------------------------------------------------- saved chats


def test_history_puts_unanswered_messages_last_and_marks_staff():
    store = Store(TEST_SETTINGS.database_url)
    store.add_incoming("1", "60", "", "text", "first")
    chat = store.chat_by_phone("60")
    store.add_incoming("2", "60", "", "text", "sent while the bot was typing")
    store.add_outgoing(chat.id, "bot", "answer to first", ok=True)
    store.add_outgoing(chat.id, "staff", "car is done", ok=True, staff_name="mei")
    store.add_outgoing(chat.id, "bot", "never arrived", ok=False)
    store.update_chat(chat.id, answered_id=1)
    assert store.history(store.chat(chat.id)) == [
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": f"answer to first\n{STAFF_TAG} car is done"},
        {"role": "user", "content": "sent while the bot was typing"},
    ]


def test_delivery_status_only_moves_forward(shop):
    shop.claude.queue = [_say("hello")]
    shop.customer_says("hi")

    def update(status):
        statuses = [{"id": "wamid.out1", "status": status}]
        payload = {"entry": [{"changes": [{"value": {"statuses": statuses}}]}]}
        assert shop.post(json.dumps(payload).encode()).status_code == 200
        return shop.store.messages(1)[-1].status

    assert [update(s) for s in ("read", "delivered", "sent")] == ["read"] * 3


def test_database_trouble_asks_meta_to_retry(shop, monkeypatch, caplog):
    def broken(*_):
        raise OperationalError("insert secret text", {}, Exception())

    monkeypatch.setattr(Store, "add_incoming", broken)
    assert shop.customer_says("secret text").status_code == 503
    assert "secret text" not in caplog.text


def test_neon_urls_get_the_right_driver():
    url = "postgresql://u:p@h/db?sslmode=require"
    assert _db_url(url) == "postgresql+psycopg://u:p@h/db?sslmode=require"
    assert _db_url("").startswith("sqlite")
