from scripts.chat_analysis import Chat, Message
from scripts.chat_db import CUSTOMER, OWNER
from scripts.english_words import count_term, count_words, is_lang, owner_lines


def chat(chat_id, *messages):
    return Chat(chat_id, [Message(None, s, t, is_voice=v) for s, t, v in messages])


def test_only_the_owners_chinese_messages_are_counted():
    lines = owner_lines(
        [
            chat(
                "a",
                (OWNER, "你的 Claim form 好了, claim 了", True),
                (OWNER, "document please", False),  # no Chinese
                (CUSTOMER, "我的 bumper", False),
            )
        ],
        "zh",
    )
    assert lines["typed"] == []
    messages, chats = count_words(lines["voice"])
    assert messages == {"claim": 1, "form": 1}  # once per message
    assert chats["claim"] == {"a"}


def test_plates_and_emails_are_not_words():
    lines = owner_lines([chat("a", (OWNER, "车牌 WXY1234 发去 someone@example.com", False))], "zh")
    assert count_words(lines["typed"])[0] == {}


def test_count_term_matches_whole_english_words_and_any_chinese():
    lines = [("a", "司机的 IC"), ("a", "police report 和 pictures"), ("b", "身份证")]
    assert count_term(lines, "ic|nric") == 1
    assert count_term(lines, "picture") == 1
    assert count_term(lines, "身份证|司机") == 2


def test_malay_needs_two_malay_words():
    assert is_lang("Bos kereta dah siap", "ms")
    assert not is_lang("Can claim insurance or not bos", "ms")
    assert not is_lang("车 dah siap", "ms")
