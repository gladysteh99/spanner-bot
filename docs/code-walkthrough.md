# Code walkthrough: spanner-bot (M1 echo bot)

What the whole app does today: Meta sends a WhatsApp message to our server, we check it really came from Meta, and we reply "Echo: <your text>".

Files, in reading order:

| File | Role |
| --- | --- |
| `app/config.py` | Loads secrets from env vars |
| `app/whatsapp.py` | Talks to Meta: check signature, parse messages, send reply |
| `app/main.py` | The web server and its 3 routes |
| `app/__init__.py`, `tests/__init__.py` | Empty; mark folders as Python packages |
| `tests/conftest.py`, `tests/test_webhook.py` | Tests |
| `pyproject.toml`, `render.yaml`, `.github/workflows/ci.yml`, `.pre-commit-config.yaml` | Config |

---

## 1. `app/config.py`

**What it does:** reads the bot's secrets (tokens, IDs) from environment variables. Like a key cabinet: everyone asks the cabinet for keys instead of keeping copies in their pocket.

```python
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict
```
`app/config.py:1-3`
- Imports. `lru_cache` = remember a function's result. `BaseSettings` = a Pydantic model that fills itself from env vars.

```python
class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
```
`app/config.py:6-7`
- One class holds all settings.
- `env_file=".env"`: also read a local `.env` file (handy on your laptop). Real env vars win over `.env`.
- `extra="ignore"`: unknown keys in `.env` don't cause an error.

```python
    whatsapp_verify_token: str
    whatsapp_app_secret: str
    whatsapp_access_token: str
    whatsapp_phone_number_id: str
    graph_api_version: str = "v23.0"
```
`app/config.py:9-13`
- Each field maps to an env var of the same name, case-insensitive (`WHATSAPP_VERIFY_TOKEN` etc.).
- First four have no default, so they are **required**: missing one = crash on first use (good: fail loud).
- What each is for:
  - `verify_token`: a password you invent; Meta repeats it during the one-time webhook handshake.
  - `app_secret`: Meta app secret; used to check every incoming POST's signature.
  - `access_token`: lets us send messages via Meta's API.
  - `phone_number_id`: which WhatsApp number we send from.
  - `graph_api_version`: Meta API version in the URL; defaults to `v23.0`.

```python
@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
```
`app/config.py:16-18`
- Builds `Settings` once, then returns the same object forever (cached).
- Used as a FastAPI dependency (see `app/main.py:19`), which is what lets tests swap it out.
- `# type: ignore[call-arg]`: type checkers think the required fields are missing; they actually come from env vars.

---

## 2. `app/whatsapp.py`

**What it does:** everything that touches Meta's WhatsApp API. Like the shop's front-desk clerk: checks the ID of whoever walks in, reads the note they hand over, and phones the customer back.

```python
"""Thin client for Meta's WhatsApp Cloud API."""

import hashlib
import hmac
import logging

import httpx

from app.config import Settings

log = logging.getLogger(__name__)
```
`app/whatsapp.py:1-11`
- Docstring, imports, and a module logger.
- `hashlib` + `hmac`: for signature checking. `httpx`: async HTTP client for calling Meta.

### Signature check

```python
def signature_is_valid(raw_body: bytes, header: str | None, app_secret: str) -> bool:
    """Check Meta's X-Hub-Signature-256 header (HMAC-SHA256 of the raw body)."""
```
`app/whatsapp.py:14-15`
- Plain words: "Did Meta really send this, or is someone faking it?"
- Meta signs every POST with our shared `app_secret`. Only Meta and we know the secret, so only Meta can make a matching signature.

```python
    if not header or not header.startswith("sha256="):
        return False
```
`app/whatsapp.py:16-17`
- No header, or wrong format → reject straight away.

```python
    expected = hmac.new(app_secret.encode(), raw_body, hashlib.sha256).hexdigest()
```
`app/whatsapp.py:18`
- Compute the signature ourselves: HMAC-SHA256 of the **raw bytes** with the secret.
- Must be the raw bytes. If you parse JSON and re-dump it, spacing/key order can change and the hash won't match.

```python
    return hmac.compare_digest(expected, header.removeprefix("sha256="))
```
`app/whatsapp.py:19`
- Compare ours to Meta's (after stripping the `sha256=` prefix).
- Why `compare_digest` not `==`: `==` stops at the first wrong character, so it answers faster for worse guesses. An attacker could time responses and guess the signature one character at a time. `compare_digest` always takes the same time (constant-time compare).

### Parsing incoming messages

```python
def extract_text_messages(payload: dict) -> list[dict]:
    """Pull {id, from, text} for each incoming text message. Ignores statuses etc."""
    out = []
```
`app/whatsapp.py:22-24`
- Plain words: open the envelope and pull out just the text messages.
- Returns a flat list of `{"id", "from", "text"}` dicts.

```python
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            for msg in change.get("value", {}).get("messages", []):
```
`app/whatsapp.py:25-27`
- Meta's webhook JSON is nested: `entry[] → changes[] → value → messages[]`. One POST can hold several messages.
- `.get(..., [])` everywhere: if a level is missing (e.g. a delivery-status update has `statuses`, not `messages`), the loop just runs zero times. No crash.

```python
                if msg.get("type") == "text":
                    out.append({"id": msg["id"], "from": msg["from"], "text": msg["text"]["body"]})
    return out
```
`app/whatsapp.py:28-30`
- Keep only `type == "text"`. Images, voice notes, buttons etc. are silently dropped for now.
- `id`: Meta's unique message id (`wamid...`), used later for dedup.
- `from`: customer's phone number (e.g. `60123456789`), used as the reply address.
- Uses `msg["..."]` (not `.get`) here: these keys are always present on a real text message, so a missing one would raise `KeyError`.

### Sending a reply

```python
async def send_text(settings: Settings, to: str, body: str) -> None:
    url = (
        f"https://graph.facebook.com/{settings.graph_api_version}"
        f"/{settings.whatsapp_phone_number_id}/messages"
    )
```
`app/whatsapp.py:33-37`
- `async`: waiting on Meta's network reply doesn't block the server.
- URL looks like `https://graph.facebook.com/v23.0/<phone_number_id>/messages`.

```python
    payload = {
        "messaging_product": "whatsapp",
        "to": to,
        "type": "text",
        "text": {"body": body},
    }
    headers = {"Authorization": f"Bearer {settings.whatsapp_access_token}"}
```
`app/whatsapp.py:38-44`
- The JSON body Meta expects for a plain text message.
- Access token goes in the `Authorization: Bearer` header.

```python
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.post(url, json=payload, headers=headers)
```
`app/whatsapp.py:45-46`
- Open an HTTP client, POST, close it. 10 s timeout so a slow Meta can't hang us forever.
- A new client per message is fine at this volume; a shared client would reuse connections later.

```python
    if resp.is_error:
        # Don't log the message body: it may contain personal data.
        log.error("send_text failed: status=%s body=%s", resp.status_code, resp.text[:300])
```
`app/whatsapp.py:47-49`
- If Meta returns 4xx/5xx, log status + first 300 chars of Meta's error response.
- Deliberately does **not** log the customer's text (PDPA / privacy).
- No retry and no exception: the failure is only logged. A network error/timeout (not an HTTP error) would raise inside the background task instead.

---

## 3. `app/main.py`

**What it does:** the web server. Like the workshop's mailbox: a "we're open" sign (`/health`), a one-time ID check with Meta (`GET /webhook`), and the slot where messages arrive (`POST /webhook`).

```python
import json
import logging
from typing import Annotated

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Query, Request, Response

from app.config import Settings, get_settings
from app.whatsapp import extract_text_messages, send_text, signature_is_valid
```
`app/main.py:1-8`
- Imports: FastAPI pieces, our settings, and the three WhatsApp helpers.

```python
logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

app = FastAPI(title="WhatsApp Repair Bot")
```
`app/main.py:10-13`
- Turn on INFO-level logging to stdout (Render shows these logs).
- `log` is defined but not used yet in this file.
- `app` is the server object. Uvicorn starts it as `app.main:app` (see `render.yaml:8`).

```python
# Meta retries webhooks; skip message ids we've already handled.
# In-memory for M1 only; moves to Postgres (unique message id) in M2.
_seen_ids: set[str] = set()
```
`app/main.py:15-17`
- Plain words: a notebook of message ids we've already answered, so we don't reply twice.
- Why needed: if Meta doesn't get a quick 200, it re-sends the same webhook. Without this, the customer gets duplicate replies.
- Why it's temporary:
  - Lives in RAM → wiped on every restart/deploy.
  - Not shared between processes → breaks with >1 worker or instance.
  - Never cleared → grows forever.
  - Fix planned: Postgres table with a unique constraint on message id.

```python
SettingsDep = Annotated[Settings, Depends(get_settings)]
```
`app/main.py:19`
- A shorthand type. Any route with `settings: SettingsDep` gets `get_settings()` injected by FastAPI.
- Why go through `Depends` instead of calling `get_settings()` directly: tests can replace it via `app.dependency_overrides` (see `tests/conftest.py:18`).

### `GET /health`

```python
@app.get("/health")
def health() -> dict:
    return {"status": "ok"}
```
`app/main.py:22-24`
- "Are you alive?" → `{"status": "ok"}`. Render pings this (`render.yaml:9`) to know the service is up.

### `GET /webhook` (Meta's one-time handshake)

```python
@app.get("/webhook")
def verify_webhook(
    settings: SettingsDep,
    mode: Annotated[str, Query(alias="hub.mode")],
    token: Annotated[str, Query(alias="hub.verify_token")],
    challenge: Annotated[str, Query(alias="hub.challenge")],
) -> Response:
    """Meta's one-time handshake: echo the challenge if the token matches."""
```
`app/main.py:27-34`
- When you register the webhook URL in Meta's dashboard, Meta calls `GET /webhook?hub.mode=subscribe&hub.verify_token=...&hub.challenge=...`.
- `Query(alias="hub.mode")`: the param name has a dot, which isn't a valid Python name, so we alias it.
- All three are required; if any is missing FastAPI returns 422 automatically.

```python
    if mode == "subscribe" and token == settings.whatsapp_verify_token:
        return Response(content=challenge, media_type="text/plain")
    raise HTTPException(status_code=403, detail="verification failed")
```
`app/main.py:35-37`
- Token matches → send back the challenge string as plain text. That's how Meta knows we own the URL.
- Otherwise → 403 Forbidden.

### `POST /webhook` (every incoming message)

```python
@app.post("/webhook")
async def receive_webhook(
    request: Request,
    background: BackgroundTasks,
    settings: SettingsDep,
) -> dict:
```
`app/main.py:40-45`
- Takes the raw `Request` (not a Pydantic model) because we need the **exact raw bytes** for the signature check.
- `BackgroundTasks`: a to-do list FastAPI runs right after the response is sent.

```python
    raw = await request.body()
    sig = request.headers.get("X-Hub-Signature-256")
    if not signature_is_valid(raw, sig, settings.whatsapp_app_secret):
        raise HTTPException(status_code=401, detail="bad signature")
```
`app/main.py:46-49`
- Read raw bytes + signature header, verify. Fake or unsigned → 401, nothing else happens.
- Check happens **before** parsing JSON, so junk from strangers is never processed.

```python
    payload = json.loads(raw)
```
`app/main.py:51`
- Now it's trusted, parse the JSON.
- Invalid JSON here would raise and return a 500 (only possible if Meta itself sent bad JSON).

```python
    for msg in extract_text_messages(payload):
        if msg["id"] in _seen_ids:
            continue
        _seen_ids.add(msg["id"])
```
`app/main.py:52-55`
- For each text message: skip it if already seen, else mark it seen.
- It's marked seen **before** the reply is sent, so if the send later fails, it won't be retried.

```python
        # Reply after returning 200, so Meta doesn't time out and retry.
        background.add_task(send_text, settings, msg["from"], f"Echo: {msg['text']}")
```
`app/main.py:56-57`
- Plain words: say "got it" to Meta first, then send the reply.
- Why `BackgroundTasks`: Meta wants a fast 200. If we waited on the outbound HTTP call (and later on Claude, which takes seconds), Meta might time out and retry → duplicates. The task runs in the same process after the response is sent.
- Reply = `"Echo: "` + the customer's text, sent to their number.

```python
    return {"status": "received"}
```
`app/main.py:59`
- Always 200 for a valid-signature POST, even if it held no text messages (e.g. status updates).

### `app/__init__.py`
- Empty. Makes `app` importable as a package (`from app.config import ...`).

---

## 4. `tests/conftest.py`

**What it does:** shared test setup. Like a stunt double: tests use fake secrets instead of real ones.

```python
TEST_SETTINGS = Settings(
    whatsapp_verify_token="test-verify-token",
    whatsapp_app_secret="test-app-secret",
    whatsapp_access_token="test-access-token",
    whatsapp_phone_number_id="123456",
    graph_api_version="v23.0",
)
```
`tests/conftest.py:7-13`
- Fake settings built directly, so tests never need a `.env` or real tokens.

```python
@pytest.fixture
def client():
    main.app.dependency_overrides[get_settings] = lambda: TEST_SETTINGS
    main._seen_ids.clear()
    yield TestClient(main.app)
    main.app.dependency_overrides.clear()
```
`tests/conftest.py:16-21`
- `dependency_overrides`: "whenever a route asks for `get_settings`, hand it `TEST_SETTINGS` instead". This is why `main.py` uses `Depends`: it skips both the env vars and the `lru_cache`.
- `_seen_ids.clear()`: reset the dedup notebook so tests don't leak into each other.
- `TestClient`: calls the app in-process, no real server. Background tasks run before the call returns, so tests can check the reply was sent.
- After `yield`: remove the override (cleanup).

`tests/__init__.py`: empty; lets `from tests.conftest import TEST_SETTINGS` work.

---

## 5. `tests/test_webhook.py`

**What it does:** 8 tests covering health, the handshake, signature checks, echo, dedup and status updates. Meta's API is faked with `respx` so nothing leaves your machine.

**Helpers (`tests/test_webhook.py:10-42`)**
- `SEND_URL` (`:10`): the URL `send_text` will hit with the fake settings.
- `sign(body)` (`:13-15`): signs a body exactly like Meta would, using the test secret.
- `text_payload(msg_id, text)` (`:18-42`): builds a realistic Meta webhook JSON with one text message from `60123456789`, returned as bytes.

**Tests**

| Test | Lines | Checks |
| --- | --- | --- |
| `test_health` | `:45-46` | `/health` returns `{"status": "ok"}` |
| `test_verify_ok` | `:49-59` | Right token → 200 and body is the challenge `"42"` |
| `test_verify_wrong_token` | `:62-67` | Wrong token → 403 |
| `test_post_rejects_bad_signature` | `:70-73` | Wrong signature → 401 |
| `test_post_rejects_missing_signature` | `:76-78` | No signature header → 401 |
| `test_post_echoes_text` | `:81-90` | Valid POST → exactly 1 send call, to `60123456789`, body `"Echo: hello"` |
| `test_duplicate_message_ignored` | `:93-100` | Same message id posted twice → only 1 send |
| `test_status_update_sends_nothing` | `:103-110` | Status-only payload → 200, 0 sends |

- `@respx.mock` + `respx.post(SEND_URL).mock(...)`: intercepts httpx calls to Meta and returns a fake 200. `route.call_count` / `route.calls[0].request` let you inspect what we "sent".
- Not tested: a non-text message (image/voice), Meta returning an error, invalid JSON.

---

## 6. `pyproject.toml`

**What it does:** the project's ID card: name, Python version, dependencies, and tool settings.

- `:1-11` Project + runtime deps: Python 3.12 only; `fastapi`, `uvicorn[standard]` (the server), `httpx` (outbound HTTP), `pydantic-settings` (env config).
- `:13-20` Dev-only deps: `pytest`, `pytest-asyncio`, `ruff`, `pre-commit`, `respx`. Not installed on Render (`--no-dev`).
- `:22-28` Ruff: 100-char lines; rule sets E/F (errors), I (import order), B (bugbear), UP (modern syntax), SIM (simplify), S (security/bandit). `S101` (assert) ignored.
- `:30-31` Tests may contain hard-coded fake secrets (`S105`, `S106` off).
- `:33-35` Pytest: look in `tests/`; `asyncio_mode = "auto"` so async tests need no decorator (none exist yet).

---

## 7. `render.yaml`

**What it does:** tells Render how to build and run the bot. Like an instruction sheet taped to the server.

- `:2-6` One web service, Python, Singapore region, `starter` plan. Comment: free tier sleeps, and a sleeping server would miss Meta's webhook timeout.
- `:7` Build: install `uv`, then install exact locked deps (`uv.lock`), no dev tools.
- `:8` Start: run uvicorn on `app.main:app`, listen on all interfaces at Render's `$PORT`.
- `:9` Render pings `/health` to check the service is up.
- `:10-20` Env vars. `sync: false` = value is entered by hand in the Render dashboard, never stored in the repo. `GRAPH_API_VERSION` is set to `v23.0` directly.

---

## 8. `.github/workflows/ci.yml`

**What it does:** on every push to `main` and every PR, GitHub runs the checks. A robot inspector.

- `:2-5` Triggers: push to `main`, any pull request.
- `:11-13` Check out code, install `uv`, install locked deps (including dev).
- `:14` `ruff check`: lint.
- `:15` `ruff format --check`: fail if code isn't formatted (doesn't fix it).
- `:16` `pytest -q`: run tests.

---

## 9. `.pre-commit-config.yaml`

**What it does:** checks that run on your laptop before each commit. A bouncer at the git door.

- `:1` Install hooks for both the `pre-commit` and `commit-msg` stages.
- `:4-9` Ruff: lint with auto-fix, then format.
- `:10-14` Block committed private keys; block large files.
- `:15-19` Commitizen: on `commit-msg`, reject messages not in Conventional Commits format (`feat(scope): ...`).

---

## How a message flows end to end

1. Customer sends "hi" on WhatsApp.
2. Meta POSTs JSON to `/webhook` with an `X-Hub-Signature-256` header (`app/main.py:40`).
3. Server reads raw bytes and the header (`app/main.py:46-47`).
4. `signature_is_valid` recomputes HMAC-SHA256 with the app secret and compares in constant time; mismatch → 401 (`app/whatsapp.py:14-19`, `app/main.py:48-49`).
5. JSON is parsed (`app/main.py:51`).
6. `extract_text_messages` walks `entry → changes → value → messages` and keeps text ones (`app/whatsapp.py:22-30`).
7. Each message id is checked against `_seen_ids`; repeats are skipped, new ones recorded (`app/main.py:53-55`).
8. A background task is queued: `send_text(..., "Echo: hi")` (`app/main.py:57`).
9. Server returns `{"status": "received"}` with 200 to Meta (`app/main.py:59`).
10. Background task POSTs to `graph.facebook.com/v23.0/<phone_number_id>/messages` with the Bearer token (`app/whatsapp.py:33-46`).
11. Customer sees "Echo: hi". If Meta returned an error, it's only logged (`app/whatsapp.py:47-49`).

---

## Known limitations / next steps

- **Dedup is in memory** (`app/main.py:17`): lost on restart, not shared across workers, grows forever. Plan: Postgres unique message id (M2).
- **Message marked seen before the send** (`app/main.py:55`): a failed reply is never retried.
- **Send failures only logged** (`app/whatsapp.py:47-49`): no retry; timeouts/network errors raise inside the background task.
- **Only text handled** (`app/whatsapp.py:28`): photos, voice notes, button replies are silently ignored.
- ~~**Bad JSON → 500**~~: fixed 19 Dec 2026; parsing errors now log and return 200.
- **New `httpx.AsyncClient` per send** (`app/whatsapp.py:45`): fine now; a shared client would reuse connections at higher volume.
- **`log` unused in `app/main.py:11`**: no request logging yet.
- **Background tasks die with the process**: a restart between "200 sent" and "reply sent" loses the reply. Plan: Postgres `jobs` table.
- **Not tested**: non-text messages, Meta error responses. (Invalid JSON and missing sender are now tested.)


## Learnings: connecting Meta to the bot (19 Dec 2026)

How the echo bot went from "deployed" to "receiving real messages". Each step tested one link in the chain:

```
phone → Meta → webhook URL → our server → signature check → parse → reply via Graph API → phone
```

| # | Symptom | What the step tested | Cause | Fix |
| --- | --- | --- | --- | --- |
| 1 | Meta: "callback URL couldn't be validated" (local tunnel) | Is anything reachable at the URL? (`curl localhost:8000/health`, `pgrep cloudflared`) | Server not running; `cloudflared` still installing; `WHATSAPP_PHONE_NUMBER_ID` still a placeholder | Start uvicorn + tunnel. Then moved to Render free tier instead |
| 2 | Render logs only show `GET /health` | Is Meta talking to this server at all? `/health` lines are Render's own probes, not Meta | Meta had never called `/webhook` on this URL | Re-check callback URL in Meta |
| 3 | Search logs for `webhook` | Did the verify handshake (`GET /webhook?hub.verify_token=…`) hit this URL? | It had: verify OK | Move on to delivery |
| 4 | Meta's **Test** button → `POST /webhook 200`, then `401 Unauthorized`, code 190 | Inbound path + signature check (passed), then the outbound send | Access token expired/invalid (24 h test token) | New token in Render. Note: the Test button's fake sender isn't an allowed recipient, so judge with a real message |
| 5 | System user token page: no permissions to pick | Does the system user have the app + WhatsApp account assigned? | App not assigned to the system user / portfolio | Used the 24 h token to unblock; permanent token still TODO |
| 6 | Real "hi" → **no** `POST /webhook` | Does Meta route the test number's real messages to our app? | WhatsApp Business Account not subscribed to the app | `POST /{WABA_ID}/subscribed_apps`; `GET` confirmed app `1198623875928988` listed |
| 7 | Real "hi" → `POST /webhook 500`, `KeyError: 'from'` | Does our parser match Meta's real payload? | Code assumed every message has `from`; this one didn't | `_sender()` falls back through `from`, `from_user_id`, `user_id`, `contacts[0].wa_id`; skips with a field-names-only log; parse errors return 200 |
| 8 | `400`, code 131030 "Recipient phone number not in allowed list" | Can the test number reply to this sender? | Gladys's phone (+1, Canada) wasn't on the test number's recipient list | API Setup → To → Manage phone number list → add + verify. Echo then worked (with a freshly generated token) |

**Lessons**

- **Read logs by path.** `GET /health` = platform probe; `GET /webhook` = verify handshake; `POST /webhook` = a real delivery. No POST means the problem is on Meta's side, not in our code.
- **Split inbound from outbound.** Meta's Test button proves Meta → us works; a real message from an allowed phone proves the whole loop.
- **401 code 190 = token problem**, not code. Test tokens expire every 24 h; use a System User token.
- **Webhook configured ≠ account subscribed.** The app also needs `subscribed_apps` on the WhatsApp Business Account.
- **Test numbers only reply to allowed recipients** (max 5); code 131030 means add the number under API Setup → To.
- **Never trust payload shape.** Use `.get()`, skip what you can't handle, log field names (not values: PDPA), and never return 500 (Meta retries 5xx).
