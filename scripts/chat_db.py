"""Read a decrypted WhatsApp msgstore.db into the same Chat/Message objects as the
.txt reader, so chat_analysis works on either.

Only one-to-one chats are read (no groups, no status updates). The owner is
`from_me = 1`. Voice notes become text when a transcript exists for their file.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path, PurePosixPath

from scripts.chat_analysis import Chat, Message

OWNER = "#owner"
CUSTOMER = "#customer"

# WhatsApp message_type values we keep
TEXT, IMAGE, AUDIO, VIDEO, DOCUMENT, GIF, STICKER = 0, 1, 2, 3, 9, 13, 20
_KEEP = (TEXT, IMAGE, AUDIO, VIDEO, DOCUMENT, GIF, STICKER)

_QUERY = """
SELECT m.chat_row_id, m.from_me, m.timestamp, m.message_type, m.text_data,
       mm.file_path, mm.media_caption, mm.raw_transcription_text
FROM message m
JOIN chat c ON c._id = m.chat_row_id
JOIN jid j ON j._id = c.jid_row_id
LEFT JOIN message_media mm ON mm.message_row_id = m._id
WHERE j.server IN ('s.whatsapp.net', 'lid')
  AND m.message_type IN (0, 1, 2, 3, 9, 13, 20)  -- same as _KEEP
  AND m.timestamp >= ?
ORDER BY m.chat_row_id, m.timestamp, m._id
"""

_VOICE_QUERY = """
SELECT mm.file_path, COALESCE(mm.media_duration, 0)
FROM message m
JOIN chat c ON c._id = m.chat_row_id
JOIN jid j ON j._id = c.jid_row_id
JOIN message_media mm ON mm.message_row_id = m._id
WHERE j.server IN ('s.whatsapp.net', 'lid')
  AND m.message_type = 2
  AND mm.file_path LIKE '%.opus'
  AND m.timestamp >= ?
ORDER BY m.timestamp DESC
"""


def _since_ms(since: str | None) -> int:
    return int(datetime.fromisoformat(since).timestamp() * 1000) if since else 0


def _connect(db: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{db}?mode=ro", uri=True)


def file_name(path: str | None) -> str | None:
    return PurePosixPath(path).name if path else None


def load_transcripts(path: Path) -> dict[str, str]:
    """{opus file name: text} from transcripts.jsonl (missing file -> empty)."""
    out: dict[str, str] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                # later rows win; suspect ones (e.g. Hokkien gibberish) count as untranscribed
                if row.get("text") and not row.get("suspect"):
                    out[row["file"]] = row["text"]
                else:
                    out.pop(row["file"], None)
    return out


def voice_files(db: Path, since: str | None = None) -> list[tuple[str, int]]:
    """(opus file name, duration in seconds) for every 1:1 voice note, newest first."""
    with _connect(db) as con:
        rows = con.execute(_VOICE_QUERY, (_since_ms(since),)).fetchall()
    return [(file_name(p), int(d or 0)) for p, d in rows]


def read_db(
    db: Path, transcripts: dict[str, str] | None = None, since: str | None = None
) -> list[Chat]:
    transcripts = transcripts or {}
    chats: dict[int, Chat] = {}
    with _connect(db) as con:
        for chat_row, from_me, ts, mtype, text, path, caption, wa_text in con.execute(
            _QUERY, (_since_ms(since),)
        ):
            chat = chats.setdefault(chat_row, Chat(f"db_{chat_row:05d}"))
            sender = OWNER if from_me else CUSTOMER
            when = datetime.fromtimestamp(ts / 1000) if ts else None
            if mtype == TEXT:
                if text:
                    chat.messages.append(Message(when, sender, text))
            elif mtype == AUDIO:
                heard = transcripts.get(file_name(path) or "") or wa_text
                # transcribed voice -> text message flagged as voice
                chat.messages.append(
                    Message(when, sender, heard or "", is_media=not heard, is_voice=True)
                )
            else:
                chat.messages.append(Message(when, sender, caption or text or "", is_media=True))
    return [c for c in chats.values() if c.messages]
