"""Synthetic msgstore.db only. Never put real customer data in tests."""

import json
import sqlite3
from datetime import datetime

import pytest

from scripts.chat_analysis import build_eval_cases
from scripts.chat_db import OWNER, load_transcripts, read_db, voice_files

T0 = int(datetime(2025, 3, 12, 9, 0).timestamp() * 1000)
MIN = 60_000
VN = "Media/WhatsApp Business Voice Notes/202511/"


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "msgstore.db"
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE jid(_id INTEGER, user TEXT, server TEXT);
        CREATE TABLE chat(_id INTEGER, jid_row_id INTEGER);
        CREATE TABLE message(_id INTEGER, chat_row_id INTEGER, from_me INTEGER,
            timestamp INTEGER, message_type INTEGER, text_data TEXT);
        CREATE TABLE message_media(message_row_id INTEGER, file_path TEXT,
            media_caption TEXT, raw_transcription_text TEXT, media_duration INTEGER);
        INSERT INTO jid VALUES (1, '60123456789', 's.whatsapp.net'),
                               (2, '120363', 'g.us'),
                               (3, 'status', 'broadcast');
        INSERT INTO chat VALUES (1, 1), (2, 2), (3, 3);
        """
    )
    msgs = [
        (1, 1, 0, T0, 0, "Boss, call me 012-345 6789, kereta rosak"),
        (2, 1, 0, T0 + MIN, 2, None),  # customer voice note
        (3, 1, 0, T0 + 2 * MIN, 1, None),  # customer photo with caption
        (4, 1, 1, T0 + 20 * MIN, 2, None),  # owner voice reply
        (5, 1, 1, T0 + 21 * MIN, 7, None),  # system message: skipped
        (6, 2, 0, T0, 0, "group chat: skipped"),
        (7, 3, 0, T0, 0, "status: skipped"),
    ]
    con.executemany("INSERT INTO message VALUES (?,?,?,?,?,?)", msgs)
    con.executemany(
        "INSERT INTO message_media VALUES (?,?,?,?,?)",
        [
            (2, VN + "PTT-20250312-WA0001.opus", None, None, 12),
            (3, "Media/WhatsApp Business Images/Private/IMG-1.jpg", "bumper ni", None, None),
            (4, VN + "PTT-20250312-WA0002.opus", None, None, 30),
        ],
    )
    con.commit()
    con.close()
    return path


def test_read_db_only_one_to_one_chats(db):
    chats = read_db(db)
    assert len(chats) == 1
    senders = [m.sender for m in chats[0].messages]
    assert senders == ["#customer", "#customer", "#customer", OWNER]


def test_untranscribed_voice_is_media(db):
    msgs = read_db(db)[0].messages
    assert msgs[1].is_voice and msgs[1].is_media and msgs[1].text == ""
    assert msgs[2].is_media and not msgs[2].is_voice and msgs[2].text == "bumper ni"


def test_transcripts_fill_voice_notes_and_feed_eval_cases(db):
    transcripts = {
        "PTT-20250312-WA0001.opus": "bila boleh datang?",
        "PTT-20250312-WA0002.opus": "esok pagi boleh",
    }
    chats = read_db(db, transcripts=transcripts)
    cases = build_eval_cases(chats, OWNER)
    assert len(cases) == 1
    c = cases[0]
    assert "<PHONE>" in c["customer"] and "bila boleh datang?" in c["customer"]
    assert "bumper ni" in c["customer"]
    assert c["customer_photos"] == 1 and c["customer_voice_notes"] == 1
    assert c["owner_reply"] == "esok pagi boleh"
    assert c["reply_wait_min"] == 18


def test_since_filters_old_messages(db):
    assert read_db(db, since="2030-01-01") == []


def test_voice_files_newest_first(db):
    assert voice_files(db) == [("PTT-20250312-WA0002.opus", 30), ("PTT-20250312-WA0001.opus", 12)]


def test_load_transcripts_skips_empty(tmp_path):
    p = tmp_path / "t.jsonl"
    rows = [
        {"file": "a.opus", "text": "hi"},
        {"file": "b.opus", "text": "", "error": "X"},
        {"file": "c.opus", "text": "кноп gibberish", "suspect": True},
    ]
    p.write_text("\n".join(json.dumps(r) for r in rows))
    assert load_transcripts(p) == {"a.opus": "hi"}
    assert load_transcripts(tmp_path / "missing.jsonl") == {}


def test_quality_flags_mark_gibberish_and_low_confidence():
    from scripts.transcribe import quality_flags

    ok = {"text": "可以，我明天得空", "segments": [{"avg_logprob": -0.3}]}
    gibberish = {"text": "喂 你인지摔摔 кноп鼻屑", "segments": [{"avg_logprob": -0.4}]}
    unsure = {"text": "我在这里坐", "segments": [{"avg_logprob": -1.4}]}
    assert quality_flags(ok)["suspect"] is False
    assert quality_flags(gibberish)["suspect"] is True
    assert quality_flags(unsure)["suspect"] is True


def test_t2s_converts_traditional():
    pytest.importorskip("opencc")  # only in the transcribe dependency group
    from scripts.transcribe import _t2s

    assert _t2s("之前我買保險有問過你爸爸了") == "之前我买保险有问过你爸爸了"


def test_corrections_fix_known_mishearings():
    from scripts.transcribe import MY_ZH_PROMPT, apply_corrections

    assert apply_corrections("那个tinter的信你有拿去吗") == "那个tinted的信你有拿去吗"
    assert apply_corrections("Tinter单跟顶特") == "tinted单跟tinted"
    assert apply_corrections("过来给他set掉这个driver的签名") == "过来给他settle掉这个driver的签名"
    assert "tinter" not in MY_ZH_PROMPT


def test_redo_skips_notes_already_redone_with_same_variant(db, tmp_path, monkeypatch, capsys):
    """Chunked redo (--limit) must move on, not redo the same notes every round."""
    import sys

    from scripts import transcribe

    voice = tmp_path / "voice"
    voice.mkdir()
    for n in ("PTT-20250312-WA0001.opus", "PTT-20250312-WA0002.opus"):
        (voice / n).write_bytes(b"x")
    out = tmp_path / "out"
    out.mkdir()
    rows = [
        {"file": "PTT-20250312-WA0001.opus", "text": "a", "lang": "zh", "variant": "turbo"},
        {"file": "PTT-20250312-WA0002.opus", "text": "b", "lang": "zh", "variant": "large+my"},
    ]
    (out / "transcripts.jsonl").write_text("\n".join(json.dumps(r) for r in rows))
    argv = ["x", str(db), str(voice), "--out", str(out), "--estimate"]
    monkeypatch.setattr(sys, "argv", [*argv, "--redo-lang", "zh", "--variant", "large+my"])
    transcribe.main()
    assert "to do now:           1 " in capsys.readouterr().out
