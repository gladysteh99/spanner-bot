# WhatsApp Repair Chatbot: Build Plan

Nov 27, 2026 · @Gladys

## Summary

Build one small web service that receives WhatsApp messages from Meta's Cloud API, asks Claude what to reply, and books slots from its own database. Everything else (photos, insurance documents, reminders, a human taking over) hangs off that service.

What the bot does:

- Answers common questions: opening hours, location, services, rough timelines.
- Reads photos of car damage and replies with a first impression and the next step. It does not quote a price (see questions at the end). It also understands voice messages by turning them into text first.
- Offers free inspection or repair slots and books them.
- Sends the insurance claim document checklist when a customer says they are claiming.
- Hands the chat to your father or a staff member when it is unsure, or when the customer asks for a person.
- Sends reminders before the appointment and a "car is ready" message.

Recommended stack, in one line each:

| Piece | Recommendation | Why |
| --- | --- | --- |
| Messaging | WhatsApp Cloud API, direct from Meta | No middleman fee; free replies inside the 24-hour window |
| AI model | Claude, routed by task: Haiku 5.5 for most replies, Sonnet 5.5 for photos and tricky chats, Opus 5.5 as fallback | Cheapest model that does each job well; all read photos and call booking tools |
| Backend | Python (FastAPI) or Node.js (TypeScript) | Both have an official Anthropic SDK |
| Database | PostgreSQL (managed, e.g. Supabase or Neon) | Bookings need transactions so two customers can't take the same slot |
| Photo storage | Cloudflare R2 or Amazon S3 | Cheap, keeps photos after Meta's links expire |
| Calendar | Slots in our own database, synced one way to Google Calendar | Your father sees bookings on his phone without a new app |
| Hosting | Render, Railway or Fly.io | HTTPS out of the box, which the webhook requires |

Rough running cost: about USD 30 to 90 a month (roughly RM 130 to 390, at an assumed RM 4.3 per USD) at a few hundred conversations, mostly hosting now that cheap models handle most replies. Details in Hosting and costs.

## Architecture

One small web app sits between WhatsApp and Claude, and it owns the database, the photos and the calendar copy.

&#91;embedded content: system architecture · 9 parts\]

A typical message: the customer sends a photo, Meta posts it to our webhook, the worker downloads the photo, Claude reads it and calls `check_availability`, and the worker sends back three slot buttons through Meta. When the bot hands over, the worker marks the chat as "human", alerts staff on WhatsApp, and stays quiet until staff close the chat. A simple staff page (or later, a shared inbox) lets your father read chats, reply, and block days off.

## WhatsApp Cloud API (Meta)

Use Meta's Cloud API directly: Meta hosts the WhatsApp side, and our server only receives webhooks and calls Meta's Graph API to send messages. A reseller (Twilio, WATI, SleekFlow) is an option only if you want their inbox app, at an extra monthly fee.

### Webhooks (receiving messages)

1. We give Meta one public HTTPS URL, for example `https://bot.yourshop.com/webhook`.
2. Verification: Meta first sends a GET with `hub.mode`, `hub.verify_token` and `hub.challenge`. The server checks the token we chose and echoes the challenge back.
3. Every incoming message, photo, button tap and delivery status then arrives as a POST with JSON.
4. The server checks the `X-Hub-Signature-256` header against the app secret, so nobody can fake messages.
5. It replies `200 OK` within a few seconds and does the slow work (Claude, database) in the background. Meta retries if we are slow, so each message is saved by its WhatsApp message id and duplicates are ignored.

### Photos (media download)

A photo arrives as a media id, not the image itself. The server:

1. Calls `GET /{media-id}` on the Graph API with our access token, and gets back a download URL plus the file type.
2. Downloads the file from that URL, again with the access token. The URL expires within minutes, so this happens right away.
3. Saves the image to our own storage (R2 or S3) and records it in the `media` table.
4. Sends the image to Claude in the same request as the customer's text.

Sending photos or PDFs back (for example the insurance checklist as a PDF) works the same way in reverse: upload to Meta, then send the media id.

### Voice messages

The transcript you see in the WhatsApp app does not reach us. Meta's own pages ([webhook reference](https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/reference/messages/audio/), [audio messages](https://developers.facebook.com/documentation/business-messaging/whatsapp/messages/audio-messages)) list only the audio file's details (`id`, `mime_type`, `sha256`, `voice`) in the webhook and no transcript field. The only transcript they mention is the one WhatsApp shows on the recipient's own phone. So the bot must turn speech into text itself. Meta's pages don't mention a transcription feature for the Cloud API.

Planned steps:

1. The webhook receives a message of type `audio` (voice notes are marked `voice: true`) and saves it like a photo: look up the media id, download it, store it. Voice notes arrive as Ogg Opus; the limit is 16 MB.
2. A speech-to-text service turns the audio into text and detects the language. The text is saved in `media.transcript`.
3. The text goes to Claude as if the customer had typed it, and the bot answers in the same language.
4. If the transcript looks unreliable (very short, garbled, or mixes languages badly), the bot says it couldn't understand the voice message and asks the customer to retype, or hands over to staff. It never guesses a booking from a poor transcript.

**Choosing the speech-to-text service.** Candidates include OpenAI's transcription models, Google Cloud Speech-to-Text, Speechmatics (which advertises English with Malay and English with Mandarin models), ElevenLabs and Deepgram. I haven't verified their accuracy on Malaysian speech, and mixing Malay, English and Chinese in one sentence is where these services struggle most. We pick by testing 20 to 30 real voice notes from your father's customers, then keep the best. Cost is usually a few US cents per minute at most (a guess), so under USD 5 a month for a small shop. A Claude Opus 5.5 call then handles the text. Voice recordings are personal data, so they follow the same notice and retention rules as photos. First test on 18 of the shop's Malaysian Chinese voice notes (Dec 2026): Whisper large-v3 with a workshop word-list prompt was closest most often; common errors were workshop words (镜子 heard as 金子, "tinted", "send", "settle") and Malaysian words such as 做么. Hokkien is not supported by Whisper and is a Day 2 item; until then the bot asks Hokkien senders to type or hands over to a person.

### Message templates

Inside the 24-hour window the bot can write anything. Outside it, it can only send templates that Meta has approved in advance. Templates we will need:

| Template | Category | When it's sent |
| --- | --- | --- |
| Appointment reminder | Utility | The day before the booking |
| Booking confirmed or changed | Utility | When staff change a booking later |
| Car is ready for collection | Utility | When the job is marked done |
| Insurance documents still missing | Utility | A few days after a claim starts |
| Follow-up or promotion | Marketing | Optional, and only to customers who agreed |

Templates are written in WhatsApp Manager, can include the customer's name and date as variables, and usually take minutes to a day to approve.

### The 24-hour customer service window

- A window opens when the customer messages us, and every new message from them restarts the 24 hours.
- While it is open, the bot can send free-form replies, photos and buttons.
- Once it closes, only templates can be sent, and only to customers who opted in. This is why reminders and "car is ready" must be templates.

### Pricing (changed on 1 October 2026)

Meta now charges per delivered message, and the rate depends on the customer's country. Messages customers send to us are always free.

| Message type | Cost since 1 Oct 2026 |
| --- | --- |
| Service replies (bot answers inside the window) | First 1,000 per month per phone number free, then about RM 0.056 each |
| Utility templates (reminders, car ready) | About RM 0.056 each, inside or outside the window |
| Marketing templates | About RM 0.35 each, the highest rate |
| Any reply to a customer who came from a Click-to-WhatsApp ad | Free for up to 7 days |

Malaysia rates from 1 October 2026, per a [respond.io rate summary](https://respond.io/zh/blog/whatsapp-api-pricing-malaysia) (not yet checked against Meta's own rate card): utility and service RM 0.0564, marketing RM 0.3467. At about 300 chats a month, almost all replies fall inside the 1,000 free service messages, so the main WhatsApp cost is the reminder and "car is ready" templates: roughly RM 20 a month (about USD 5), our estimate. A payment method must be on file in Meta's Billing Hub, or service replies stop.

Meta's own pages disagree on the 1,000 free service messages (one lists them, the other says no free tier), so we check Meta's Malaysia rate card before launch. Decided: WhatsApp is billed in ringgit (MYR). MYR must be selected when the WhatsApp Business Account is created (possible for accounts created from 1 April 2026), and the currency can't be changed afterwards. Sources: [Meta pricing page](https://developers.facebook.com/documentation/business-messaging/whatsapp/pricing), [Meta pricing changes for service and utility messages](https://developers.facebook.com/documentation/business-messaging/whatsapp/pricing/non-template-messages/).

## AI model (Claude)

Use Claude through the Anthropic API, with a different model per task to keep costs down. All three models read photos and can call our booking functions. Routing lives in one table in `app/llm.py` (`pick_model(task)`), so changing a model is a one-line change.

| Task | Model | Input / output price per 1M tokens |
| --- | --- | --- |
| FAQs, greetings, booking via tools, reminders wording (about 80% of replies) | Claude Haiku 5.5 (`claude-haiku-5-5`) | USD 0.10 / 0.50 |
| Damage photos, insurance questions, messy mixed-language chats | Claude Sonnet 5.5 (`claude-sonnet-5-5`) | USD 2 / 10 |
| Fallback: Haiku unsure, angry customer, last try before handoff | Claude Opus 5.5 (`claude-opus-5-5`), effort `low` | USD 4 / 20 |

Routing rules:

- Route by task type, not message by message inside one chat. Prompt caches are per model, so flipping models mid-chat loses the cache.
- Start every route on the cheapest model and move a task up a tier only when the eval shows it failing there.
- Escalate to Opus when Haiku calls `handoff_to_human`, returns low confidence, or the customer repeats themselves; if Opus also struggles, hand over to a person.

**Chinese models (Qwen and others): not for now.** At this volume Haiku 5.5 already costs a few dollars a month, so the saving is small. Against that: sending customer photos and plate numbers to a China-based provider is a harder cross-border transfer under the PDPA (Alibaba Cloud's Singapore region helps but doesn't settle it), tool calling and Malay/Manglish quality are unproven for our use, and self-hosting open Qwen weights needs a GPU that costs more than Haiku. Because routing is one table, a Qwen adapter can be scored against the same eval in Week 7 (M6) if we still want the comparison.

### How the bot uses Claude

Each time a customer writes, the server sends Claude:

- A fixed instruction text: who the shop is, hours, address, services, tone, languages, and rules (never quote a price, hand over when unsure).
- The insurance document checklist and FAQ answers, kept in the database so your father can edit them.
- The last few messages of this chat, plus any photo.

Claude can call these functions ("tools"), which our server runs:

| Tool | What it does |
| --- | --- |
| `check_availability` | Lists open slots for a date range and job type |
| `book_appointment` | Books a slot for this customer and car |
| `reschedule_or_cancel` | Changes an existing booking |
| `get_insurance_checklist` | Returns the claim documents list (by insurer, if it differs) |
| `save_vehicle_details` | Stores plate number, make and model |
| `handoff_to_human` | Pauses the bot and alerts staff on their phone |

### Photo handling rules

- Claude describes what it sees ("dent and scratches on the rear bumper, tail light looks cracked") and asks for more angles if needed.
- It gives a rough size of job (minor, medium, major) only if your father agrees, never a price.
- It always offers an inspection slot, since the real quote happens in the workshop.

### Cost estimate (a guess)

Assumes 300 conversations a month, about 8 bot replies each, a photo in a third of them, and the fixed instructions cached (cached input costs USD 0.20 per 1M tokens). That is roughly 2,400 Claude calls a month:

| Setup | Estimated monthly AI cost |
| --- | --- |
| Routed (about 80% Haiku, 15% Sonnet, 5% Opus), recommended | USD 10 to 20 |
| Everything on Opus 5.5 | USD 40 to 100 |
| Everything on Haiku 5.5 | Under USD 5, but weaker on photos and tricky chats |

Technical notes for whoever builds it: set effort `low` on every route to start (Opus 5.5 and Haiku 5.5 default to `medium`); log the model per call in `llm_calls` so cost per route is visible; turn on prompt caching; and handle the `refusal` stop reason with the server-side fallback option. Prices are from Anthropic's current model list as of the date above.

## Appointment booking

Keep the booking rules and slots in our own database, and copy each booking to a Google Calendar your father already uses. The database is the single source of truth, so two customers can never grab the same slot, and the calendar is just his view of it.

| Option | Pros | Cons |
| --- | --- | --- |
| Own slots table + one-way Google Calendar sync (recommended) | Full control of rules (bays, job length); no double booking; free | We build a small staff page to block days off |
| Google Calendar as the only store | Your father edits bookings directly | Hard to model bays and job lengths; race conditions |
| Cal.com or Calendly | Ready-made booking pages | Monthly fee; built for meetings, not workshop bays |

### Booking rules we need from you

- Opening hours per day, and public holidays.
- How many cars can be inspected at once (bays or staff).
- How long an inspection takes, and whether repairs are booked by the bot or only after inspection.
- How far ahead customers can book, and the cut-off for same-day.

### Flow

1. Customer asks "how soon can I come in?"
2. Claude calls `check_availability` and offers the next 3 open slots as WhatsApp buttons.
3. Customer taps one; Claude calls `book_appointment`, which locks the slot in one database transaction.
4. The server confirms in chat, adds the event to Google Calendar, and schedules a reminder template for the day before.

## Database design

Twelve PostgreSQL tables cover it. A customer is identified by their WhatsApp number; one customer can have several cars, chats, bookings and claims.

| Table | Main columns | Purpose |
| --- | --- | --- |
| `customers` | id, wa\_phone (unique), name, language, opted\_in\_at, created\_at | One row per WhatsApp number |
| `vehicles` | id, customer\_id, plate\_no, make, model, year, colour | A customer's cars |
| `conversations` | id, customer\_id, status (bot, human, closed), window\_expires\_at, assigned\_staff\_id | One open chat per customer; tracks the 24-hour window and handoff |
| `messages` | id, conversation\_id, wa\_message\_id (unique), direction (in/out), type (text, image, button, template), body, sender (customer, bot, staff), status (sent, delivered, read, failed), created\_at | Full chat history; the unique id stops duplicate webhook processing |
| `media` | id, message\_id, wa\_media\_id, mime\_type, storage\_url, ai\_description, transcript, transcript\_language | Damage photos and files we keep |
| `appointments` | id, customer\_id, vehicle\_id, slot\_start, slot\_end, bay\_id, job\_type (inspection, repair), status (booked, done, cancelled, no-show), notes, gcal\_event\_id | Bookings |
| `bays` | id, name, active | Lifts or staff that limit how many cars fit at once |
| `business_hours` | weekday, opens\_at, closes\_at; plus `closures` (date, reason) | Rules for working out free slots |
| `insurance_claims` | id, customer\_id, vehicle\_id, insurer, claim\_no, status (docs pending, submitted, approved, repairing, done), created\_at | One row per claim |
| `claim_documents` | id, claim\_id, doc\_type\_id, media\_id, received\_at | Which required documents a customer has sent |
| `doc_types` | id, name, description, insurer (blank = all), required | The insurance checklist, editable by staff |
| `faqs` | id, question, answer, active | Answers the bot can rely on, editable by staff |

Also useful: `staff` (id, name, wa\_phone, role) for handoff alerts, and `scheduled_messages` (id, customer\_id, template\_name, send\_at, sent\_at) for reminders.

Photos themselves live in object storage, not the database; the database only holds their address. Customer data is personal data, so we keep it in one region, encrypt backups, and set how long chats are kept (question below).

## Hosting and rough monthly costs

One always-on small server plus a managed database is enough for a single workshop; total is roughly USD 30 to 90 a month. All figures are estimates at 300 conversations a month and should be checked against each provider's page before signing up.

| Item | Suggested provider | Rough cost per month (USD) |
| --- | --- | --- |
| Claude API | Anthropic | 10 to 20 (routed Haiku / Sonnet / Opus) |
| App server (webhook + background worker) | Render, Railway or Fly.io | 7 to 25 |
| PostgreSQL | Supabase or Neon | 0 to 25 |
| Photo storage | Cloudflare R2 or Amazon S3 | Under 2 |
| WhatsApp messages | Meta | About 5 (roughly RM 20) |
| Domain name | Any registrar | About 1 |
| Google Calendar | Google Workspace or a free Gmail | 0 |

One-off costs: none required by Meta or Anthropic. Business verification on Meta is free but needs business registration documents.

The server must be always on (not "sleeps when idle"), because Meta's webhook expects a reply within seconds.

## Malaysia specifics

The shop is in Malaysia, which changes a few things. Where a point rests on a guess or a secondary source, it says so.

### Languages

- The bot should reply in the language the customer writes in: Malay, English or Chinese, and mixed messages ("Manglish"). Claude handles these; we will test with real example chats from your father's customers.
- Templates are approved per language, so each template (reminder, car ready, documents missing) needs an English, a Malay and a Chinese version. Guess: three languages is enough to start.

### Personal data law (PDPA)

Malaysia's Personal Data Protection Act was amended in 2025. This summary comes from a [law-firm article from July 2025](https://www.mayerbrown.com/en/insights/publications/2025/07/from-legislative-reform-to-practical-guidance-key-amendments-to-malaysias-pdpa-and-the-launch-of-cross-border-transfer-guidelines), not the Act itself, and is not legal advice. A Malaysian adviser should confirm what applies to a small workshop.

| Rule | What it means for this bot |
| --- | --- |
| Customer chats, phone numbers and car photos are personal data | The shop is the "data controller" and is responsible for them |
| Breach notification (from June 2025) | We need a plan to report a leak to the regulator, and to customers if serious harm is likely |
| Data protection officer (from June 2025) | At least one named person, who can be your father; to confirm for a business this size |
| Sending data abroad | Meta, Anthropic and most hosts store data outside Malaysia, so customers must be told in writing where their data goes, and the shop keeps a record of each provider and country |
| Penalties | Up to RM 1 million for breaching the data principles |

In practice: the bot's first message tells the customer it is an automated assistant and that their chat and photos are processed by WhatsApp, an AI provider and a hosting provider abroad, with a link to a short privacy notice. We also set how long chats and photos are kept (question below).

### Hosting region

Singapore is the closest region on most hosts and gives fast replies. Some providers have Malaysian regions, which may help with the data-abroad rules; the cost and fit need checking, so treat this as an open item. WhatsApp and Claude themselves remain outside Malaysia either way.

### Business verification and phone number

Meta's business verification will likely ask for the company's registration documents (for a Malaysian company, an SSM registration; our guess). Use the shop's Malaysian number (+60); question below about whether it is on the WhatsApp Business app today.

## Accounts and setup steps

About six accounts are needed, and Meta's business verification is the slowest step (days to a couple of weeks), so start it first. Nothing has been set up yet.

### Meta and WhatsApp

- [ ] Create a Meta Business portfolio (business.facebook.com) for the workshop, using a business email.
- [ ] Start business verification with the company registration documents.
- [ ] Create an app at developers.facebook.com (type "Business") and add the WhatsApp product. Meta gives a free test number for development.
- [ ] Decide the real phone number. A number already used in the WhatsApp Business app can either be moved to the API, or (our guess, to confirm) kept in the app alongside the API through Meta's coexistence option.
- [ ] Register the number, set the display name (Meta approves it) and the profile: logo, address, hours.
- [ ] Create a system user and a permanent access token with `whatsapp_business_messaging` and `whatsapp_business_management` permissions.
- [ ] Add a payment method in Billing Hub, and make sure the WhatsApp Business Account was created with MYR as its billing currency (it can't be changed later).
- [ ] Submit the message templates listed above for approval.
- [ ] Set the webhook URL and verify token, and subscribe to `messages`.

### Anthropic

- [ ] Create an account at console.anthropic.com, add billing, and create an API key.
- [ ] Set a monthly spend limit so costs can't run away.

### Hosting and storage

- [ ] Buy a domain for the company website (`site/`), and reuse it for the bot, for example bot.yourshop.com.
- [ ] Create the app server (Render, Railway or Fly.io) and the PostgreSQL database.
- [ ] Create an R2 or S3 bucket for photos.
- [ ] Store all keys as secrets on the host, never in the code.

### Google Calendar

- [ ] Pick the calendar your father uses, create a Google Cloud project, enable the Calendar API, and share the calendar with a service account.

### Content to collect from the shop

- [ ] The insurance claim document list (and any per-insurer differences).
- [ ] FAQs and their answers, services offered, hours, address, map link.
- [ ] Booking rules: bays, inspection length, holidays.
- [ ] Who receives handoff alerts, and on which phone.

## Guesses and questions for Gladys

The plan above rests on a few guesses; the answers below would change costs, templates or bot behaviour.

### Guesses made

| Guess | Where it matters |
| --- | --- |
| About 300 WhatsApp conversations a month | All cost estimates |
| The bot should not quote prices from photos | AI rules, liability |
| One workshop location | Booking and database |
| Customers book an inspection first, repairs come after | Booking flow |
| Your father or one staff member takes over chats | Handoff design |
| A number on the WhatsApp Business app can stay there via coexistence | Phone number setup |

### Questions

- [ ] Decided: bill WhatsApp in MYR. It must be selected when the WhatsApp Business Account is created.
- [ ] Which phone number should the bot use, and is it on the WhatsApp Business app today with chat history to keep?
- [ ] Roughly how many customer chats a week?
- [ ] Which languages do customers write in? We assume Malay, English and Chinese, often mixed. Could you share a few real voice notes (with the customer's permission) so we can test speech-to-text?
- [ ] May the bot say the size of a job (minor, medium, major) from photos, or only describe damage and book an inspection?
- [ ] Can you send the insurance claim document list? Does it differ by insurer?
- [ ] Opening hours, holidays, number of bays, and how long an inspection takes?
- [ ] Does your father use Google Calendar, or another calendar?
- [ ] Who should get handoff alerts, and how fast should they reply?
- [ ] How long should chats and photos be kept?
- [ ] Is there a monthly budget we should design for?
- [ ] Is the company registered, so Meta's business verification can go through?
