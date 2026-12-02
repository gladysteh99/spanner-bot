# CLAUDE.md: WhatsApp Repair Chatbot (spanner-bot)

Project context for Claude Code. See the two plan files in this folder for detail.

## The project

- A chatbot on the **WhatsApp Business API** (Meta Cloud API, direct) for Gladys's father's **automotive repair workshop in Malaysia**.
- The bot answers customer questions and **books appointments** (inspection slots first, repairs after).
- Customers often send **photos of car damage** and ask how soon they can come in. The bot describes the damage, never quotes a price, and offers an inspection slot.
- Most customers **claim through insurance**, so the bot sends the list of documents needed for a claim. **That list is still to be provided** by Gladys's father; use a placeholder in the `doc_types` table until then.
- Also planned: voice notes (speech-to-text), handoff to a human, reminders and "car is ready" templates.
- Architecture may use **cloud storage** (Cloudflare R2 or S3) for photos and voice notes.
- **Repo:** private GitHub repo `gladysteh99/spanner-bot` (this folder). Code lives in `app/`, tests in `tests/`.

## Files in this folder

- `whatsapp-chatbot-build-plan.md`: architecture, Meta/Claude/booking details, 12-table Postgres schema, costs, Malaysia (PDPA) rules, setup checklist, open questions.
- `whatsapp-chatbot-project-schedule.md`: day-by-day plan with "done when" checks, milestones M1 to M10, eval targets, risks.
- Build plan doc online: https://claude.ai/artifact/5yckJ2EiykYDaX9JNiamPY

## Stack (decided in the plans)

Python 3.12 + FastAPI, `uv`, `ruff`, `pytest`, pre-commit · PostgreSQL on Neon or Supabase (Singapore) with Alembic, `pgvector` later · Render (Singapore, always-on) · Cloudflare R2 private bucket · Claude Opus 5.5 (`claude-opus-5-5`), effort `low`, prompt caching · background jobs in a Postgres `jobs` table (no Redis) · GitHub Actions CI · Sentry. Claude tools: `check_availability`, `book_appointment`, `reschedule_or_cancel`, `get_insurance_checklist`, `save_vehicle_details`, `handoff_to_human`. Keys live only in environment secrets, never in code.

## Schedule (Gladys: 2 h weekdays, 4 h weekend days)

| Weeks | Dates | Milestone |
| --- | --- | --- |
| 0 | 28 to 29 Nov | Meta business verification submitted; shop facts written down |
| 1 | 30 Nov to 6 Dec | **M1** echo bot on Meta's test number, deployed, CI green |
| 2 | 7 to 13 Dec | **M2** Claude answers FAQs in EN/MS/ZH; first eval score |
| 3 to 4 | 14 to 27 Dec | **M3** booking by button tap, synced to Google Calendar |
| 5 | 28 Dec to 3 Jan | **M4** damage photos + insurance document list |
| 6 | 4 to 10 Jan | **M5** voice notes; speech-to-text picked by bake-off |
| 7 | 11 to 17 Jan | **M6** "all FAQs in prompt" vs RAG comparison |
| 8 | 18 to 24 Jan | **M7** handoff + staff dashboard |
| 9 | 25 to 31 Jan | **M8** reminders, PDPA docs, monitoring, security |
| 10 to 12 | 1 to 21 Feb | Buffer (CNY), pilot (**M9**), soft launch (**M10**) |
| 13 to 14 | 22 Feb to 7 Mar | Portfolio write-up; Week 14 spare |

Progress: M1 echo bot code written (webhook verify + signature check + echo, 8 tests passing, CI and `render.yaml` ready). Waiting on the Meta business portfolio before connecting the test number. Render deploy not yet confirmed; ask Gladys.

Rules: only Meta's test number and Gladys's own phones talk to the bot until the pilot (Week 11). Real customer photos, voice notes and chats never go in a public repo.

## Commit messages

All commits follow the Commitizen (Conventional Commits) format: `<type>(<optional scope>): <subject>`

- Types: `feat`, `fix`, `docs`, `style`, `refactor`, `perf`, `test`, `build`, `ci`, `chore`, `revert`
- Subject: imperative, lowercase, no trailing period, max ~72 chars (e.g. `feat(webhook): echo incoming text messages`)
- Breaking changes: `feat!: ...` or a `BREAKING CHANGE:` footer

## Open questions (waiting on Gladys or her father)

- Insurance claim document list, and whether it differs by insurer (needed by 2 Jan).
- Booking rules: hours, breaks, holidays, bays, inspection length, how far ahead, same-day cut-off (needed by 14 Dec).
- May the bot size a job (minor/medium/major) from a photo, or only describe it?
- Which phone number the bot uses, and whether it's on the WhatsApp Business app today (coexistence vs migration).
- Is Meta business verification submitted/approved? It blocks the real number and templates.
- Chat volume, languages (assumed Malay, English, Chinese, mixed), handoff person and response time, retention period, monthly budget, which calendar the father uses.
- Decided: WhatsApp billed in MYR, chosen when the WhatsApp Business Account is created (can't change later).
