"""Which English words does the shop use inside Chinese or Malay messages? (local, counts only)

Usage:
  uv run python -m scripts.english_words ~/Desktop/wa-data/msgstore.db \
      --transcripts ~/Desktop/wa-data/analysis/transcripts.jsonl
  ... --lang ms                                    # Malay messages (default zh)
  ... --pairs "windscreen=挡风玻璃,document=文件"   # English vs local word, head to head

Prints words and totals, never messages. A word must appear in --min-chats different chats
and in the system word list (or be typed in --pairs), so customer names stay out.
"""

from __future__ import annotations

import argparse
import re
from collections import Counter, defaultdict
from pathlib import Path

from scripts.chat_analysis import Chat
from scripts.chat_db import OWNER, load_transcripts, read_db

_HAN = re.compile(r"[一-鿿]")
# Common Malay words that English doesn't have. Two different ones make a message Malay, so
# English with a stray "lah" or "boleh" isn't counted.
_MALAY = re.compile(
    r"\b(saya|awak|kami|kita|boleh|tak|tidak|ada|bila|berapa|kereta|nak|dah|sudah|ini|itu|yang|"
    r"esok|hari|encik|bos|kat|dekat|pukul|mana|apa|macam|sini|sana|untuk|dengan|dari|kalau|"
    r"nanti|lepas|belum|sikit|ambil|hantar|siap|minggu|pagi|petang|tolong|bagi|dia|orang)\b",
    re.IGNORECASE,
)
_URL = re.compile(r"https?://\S+|\S+@\S+")
_WORD = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{3,}(?![A-Za-z0-9])")
WORD_LIST = Path("/usr/share/dict/words")

# {"typed" | "voice": [(chat_id, text), ...]}
Lines = dict[str, list[tuple[str, str]]]


def is_lang(text: str, lang: str) -> bool:
    if lang == "zh":
        return bool(_HAN.search(text))
    return not _HAN.search(text) and len({w.lower() for w in _MALAY.findall(text)}) >= 2


def owner_lines(chats: list[Chat], lang: str) -> Lines:
    """The owner's messages in Chinese ("zh") or Malay ("ms"), English mixed in or not."""
    out: Lines = {"typed": [], "voice": []}
    for chat in chats:
        for m in chat.messages:
            if m.sender == OWNER and is_lang(m.text, lang):
                text = _URL.sub(" ", m.text)
                out["voice" if m.is_voice else "typed"].append((chat.chat_id, text))
    return out


def count_words(lines: list[tuple[str, str]]) -> tuple[Counter, dict[str, set[str]]]:
    """(messages per word, chats per word); a word counts once per message."""
    messages: Counter = Counter()
    chats: dict[str, set[str]] = defaultdict(set)
    for chat_id, text in lines:
        for word in {w.lower() for w in _WORD.findall(text)}:
            messages[word] += 1
            chats[word].add(chat_id)
    return messages, chats


def count_term(lines: list[tuple[str, str]], term: str) -> int:
    """Messages containing any of the |-separated spellings."""
    alts = [re.escape(t) for t in term.split("|")]
    pattern = "|".join(a if _HAN.search(a) else rf"(?<![A-Za-z]){a}s?(?![A-Za-z])" for a in alts)
    return sum(bool(re.search(pattern, text, re.IGNORECASE)) for _, text in lines)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("db", type=Path)
    p.add_argument("--transcripts", type=Path)
    p.add_argument("--lang", choices=("zh", "ms"), default="zh")
    p.add_argument("--since")
    p.add_argument("--min-chats", type=int, default=10)
    p.add_argument("--top", type=int, default=120)
    p.add_argument("--pairs", help='"english|alt=local|local,..."')
    args = p.parse_args()

    transcripts = load_transcripts(args.transcripts.expanduser()) if args.transcripts else {}
    lines = owner_lines(read_db(args.db.expanduser(), transcripts, args.since), args.lang)
    print(f"owner {args.lang} messages: typed {len(lines['typed'])}, voice {len(lines['voice'])}")

    if args.pairs:
        print(f"{'english':<28}{'local':<28}{'typed':>12}{'voice':>12}")
        for pair in args.pairs.split(","):
            en, zh = pair.strip().split("=")
            cells = [f"{count_term(lines[k], en)}/{count_term(lines[k], zh)}" for k in lines]
            print(f"{en:<28}{zh:<28}{cells[0]:>12}{cells[1]:>12}")
        return

    known = {w.strip() for w in WORD_LIST.read_text().splitlines() if w[:1].islower()}
    for kind, rows in lines.items():
        messages, chats = count_words(rows)
        common = [(w, n) for w, n in messages.most_common() if len(chats[w]) >= args.min_chats]
        shown = [(w, n) for w, n in common if w in known or w.removesuffix("s") in known]
        print(f"\n{kind}: {len(shown)} words ({len(common) - len(shown)} hidden, not in word list)")
        print(", ".join(f"{w} {n}" for w, n in shown[: args.top]))


if __name__ == "__main__":
    main()
