# spanner-bot

A WhatsApp assistant for a family-run car repair workshop in Malaysia. Customers message the shop's WhatsApp number; the bot answers questions, looks at damage photos, books inspection slots and lists the documents needed for insurance claims. It replies in English, Malay and Chinese.

**Status:** M1. An echo bot that verifies Meta's webhook and replies to text messages.

## How it works

```
Customer ──WhatsApp──▶ Meta Cloud API ──webhook──▶ FastAPI (Render, Singapore)
                                                     │  checks signature, returns 200 fast
                                                     └─▶ background task ──▶ reply via Graph API
```

Planned: Claude for conversation and photo descriptions, Postgres for customers and bookings, Google Calendar sync, voice-note transcription, handoff to staff.

## Stack

Python 3.12 · FastAPI · uv · ruff · pytest · GitHub Actions · Render

Later: PostgreSQL (Neon, Singapore) + Alembic · Cloudflare R2 · Claude API · Sentry

## Run locally

```bash
uv sync
cp .env.example .env        # fill in values from Meta's developer dashboard
uv run uvicorn app.main:app --reload
uv run pytest
```

To let Meta reach your laptop, expose port 8000 with a tunnel (e.g. `cloudflared tunnel --url http://localhost:8000`) and use `<tunnel-url>/webhook` as the callback URL.

## Configuration

| Variable | Where to find it |
| --- | --- |
| `WHATSAPP_VERIFY_TOKEN` | Any random string you choose; paste the same value into Meta's webhook settings |
| `WHATSAPP_APP_SECRET` | Meta app → Settings → Basic |
| `WHATSAPP_ACCESS_TOKEN` | Meta app → WhatsApp → API Setup |
| `WHATSAPP_PHONE_NUMBER_ID` | Meta app → WhatsApp → API Setup |
| `GRAPH_API_VERSION` | Defaults to `v23.0` |

Secrets live only in `.env` (git-ignored) and Render's environment settings.

## Endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/health` | Liveness check for Render |
| GET | `/webhook` | Meta's verification handshake |
| POST | `/webhook` | Incoming messages (HMAC-SHA256 signature checked) |

## Deploy

Render reads `render.yaml`: **New → Blueprint →** pick this repo, then set the four `WHATSAPP_*` secrets. It uses an always-on plan because Meta expects a webhook reply within seconds.

## Privacy

Customer messages, photos and voice notes are personal data under Malaysia's PDPA. They never go in this repo, and logs leave out message content.
