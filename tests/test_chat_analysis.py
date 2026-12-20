"""Synthetic chats only. Never put real customer chats in tests."""

import io
import zipfile

import pytest

from scripts.chat_analysis import (
    anonymise,
    build_eval_cases,
    detect_owner,
    guess_lang,
    parse_chat,
    read_zip,
)

ANDROID = """\
12/03/2025, 09:15 - Messages and calls are end-to-end encrypted.
12/03/2025, 09:15 - Ali Bin Abu: Hi boss, bila boleh hantar kereta?
12/03/2025, 09:16 - Ali Bin Abu: <Media omitted>
12/03/2025, 09:40 - Bengkel Maju: Esok pagi boleh, 9am
ok bawa IC sekali
12/03/2025, 09:41 - Ali Bin Abu: ok terima kasih
"""

IOS = """\
[3/14/25, 9:15:02 PM] Bengkel Maju: ‎image omitted
[3/14/25, 9:16:10 PM] Mei Ling: 请问几点开门？
[3/14/25, 9:20:00 PM] Bengkel Maju: 8:30am open
"""


def test_parse_android_multiline_and_media():
    chat = parse_chat(ANDROID, "c1")
    assert [m.sender for m in chat.messages] == [
        "Ali Bin Abu",
        "Ali Bin Abu",
        "Bengkel Maju",
        "Ali Bin Abu",
    ]
    assert chat.messages[1].is_media
    assert chat.messages[2].text == "Esok pagi boleh, 9am\nok bawa IC sekali"
    assert chat.messages[0].ts.day == 12 and chat.messages[0].ts.month == 3


def test_parse_ios_month_first_with_ampm():
    chat = parse_chat(IOS, "c2")
    assert len(chat.messages) == 3
    ts = chat.messages[1].ts
    assert (ts.month, ts.day, ts.hour) == (3, 14, 21)


def test_owner_detection():
    chats = [parse_chat(ANDROID, "c1"), parse_chat(IOS, "c2")]
    assert detect_owner(chats) == "Bengkel Maju"


def test_eval_cases_pair_customer_turn_with_owner_reply():
    chats = [parse_chat(ANDROID, "c1"), parse_chat(IOS, "c2")]
    cases = build_eval_cases(chats, "Bengkel Maju")
    assert len(cases) == 2
    first = cases[0]
    assert first["customer"] == "Hi boss, bila boleh hantar kereta?"
    assert first["customer_photos"] == 1
    assert first["owner_reply"].startswith("Esok pagi boleh")
    assert first["reply_wait_min"] == 24
    assert first["lang"] == "ms" and first["is_question"]
    assert cases[1]["lang"] == "zh"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("call me 012-345 6789", "call me <PHONE>"),
        ("my plate WXY 1234", "my plate <PLATE>"),
        ("plate vba1234a ok", "plate <PLATE> ok"),
        ("IC 900101-14-5678", "IC <IC>"),
        ("email a.b@gmail.com", "email <EMAIL>"),
        ("see https://x.co/abc", "see <URL>"),
        ("cost RM 500 only", "cost RM 500 only"),
        ("come at 3 pm", "come at 3 pm"),
    ],
)
def test_anonymise_patterns(raw, expected):
    assert anonymise(raw, []) == expected


def test_anonymise_sender_names():
    assert anonymise("thanks Ali, see you", ["Ali Bin Abu"]) == "thanks <NAME>, see you"


def test_guess_lang():
    assert guess_lang("几点开门") == "zh"
    assert guess_lang("boleh datang esok?") == "ms"
    assert guess_lang("can come tomorrow?") == "en"


def test_read_zip_prefers_txt_and_reads_nested(tmp_path):
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as z:
        z.writestr("WhatsApp Chat with Mei.txt", IOS)
    path = tmp_path / "chats.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("WhatsApp Chat with Ali.txt", ANDROID)
        z.writestr("WhatsApp Chat with Ali.md", ANDROID)
        z.writestr("nested.zip", inner.getvalue())
        z.writestr("__MACOSX/._junk.txt", "x")
    chats = read_zip(path)
    assert len(chats) == 2


def test_read_folder_of_per_chat_zips(tmp_path):
    for name, body in [("Ali", ANDROID), ("Mei", IOS)]:
        with zipfile.ZipFile(tmp_path / f"WhatsApp Chat - {name}.zip", "w") as z:
            z.writestr(f"WhatsApp Chat with {name}.txt", body)
            z.writestr("IMG-20250312-WA0001.jpg", b"\xff\xd8")
    (tmp_path / ".DS_Store").write_bytes(b"x")
    assert len(read_zip(tmp_path)) == 2
