"""Turn exported WhatsApp chats into FAQ candidates and eval cases.

Runs 100% locally. Reads a zip of WhatsApp "Export chat" .txt files (Android or
iOS format), anonymises every message, then writes:

  <out>/eval_cases.jsonl     customer turn -> owner reply pairs (for the M2 eval)
  <out>/faq_candidates.md    clustered customer questions + typical owner replies
  <out>/faq_candidates.csv   same, one row per cluster

Only counts are printed to the terminal, never message text.

Usage:
  uv run --group analysis python -m scripts.chat_analysis ~/wa-data/chats.zip
  uv run --group analysis python -m scripts.chat_analysis ~/wa-data/chats/   (folder of zips)
  uv run --group analysis python -m scripts.chat_analysis ~/wa-data/msgstore.db --since 2023-01-01
  uv run --group analysis python -m scripts.chat_analysis chats.zip --owner "Bengkel ABC"
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath

# ---------------------------------------------------------------- parsing

# Invisible marks WhatsApp sprinkles into exports.
_INVISIBLE = dict.fromkeys(map(ord, "‎‏‪‬﻿"), None)

# "31/12/2024, 21:15 - Name: text"  (Android)
# "[31/12/2024, 9:15:02 PM] Name: text"  (iOS)
_LINE = re.compile(
    r"^\[?(?P<date>\d{1,4}[/.\-]\d{1,2}[/.\-]\d{2,4}),?\s+"
    r"(?P<time>\d{1,2}[:.]\d{2}(?:[:.]\d{2})?(?:\s?[AaPp]\.?\s?[Mm]\.?)?)\]?"
    r"\s?[-–]?\s?(?P<rest>.*)$"
)
_SENDER = re.compile(r"^(?P<sender>[^:]{1,60}):\s?(?P<text>.*)$", re.DOTALL)

_MEDIA = re.compile(
    r"<media omitted>|<attached:|\(file attached\)|image omitted|video omitted|"
    r"audio omitted|sticker omitted|document omitted|gif omitted|"
    r"^(IMG|VID|PTT|AUD|STK|DOC)-\d{8}-WA\d+",
    re.IGNORECASE,
)
_VOICE = re.compile(r"audio omitted|^PTT-|^AUD-|\.opus", re.IGNORECASE)
_SKIP = re.compile(
    r"this message was deleted|you deleted this message|^null$|"
    r"messages and calls are end-to-end encrypted|missed voice call|missed video call",
    re.IGNORECASE,
)


@dataclass
class Message:
    ts: datetime | None
    sender: str
    text: str
    is_media: bool = False
    is_voice: bool = False


@dataclass
class Chat:
    chat_id: str
    messages: list[Message] = field(default_factory=list)

    @property
    def senders(self) -> Counter:
        return Counter(m.sender for m in self.messages)


def _day_first(dates: list[str]) -> bool:
    """Guess d/m vs m/d for one file. Malaysia defaults to day-first."""
    for d in dates:
        parts = re.split(r"[/.\-]", d)
        if len(parts[0]) == 4:  # yyyy-mm-dd
            return False
        a, b = int(parts[0]), int(parts[1])
        if a > 12:
            return True
        if b > 12:
            return False
    return True


def _parse_ts(date: str, time: str, day_first: bool) -> datetime | None:
    time = re.sub(r"[\s.]", "", time.replace(" ", " ")).upper()
    time = time.replace("AM", " AM").replace("PM", " PM").strip()
    parts = re.split(r"[/.\-]", date)
    if len(parts[0]) == 4:
        y, m, d = parts
    elif day_first:
        d, m, y = parts
    else:
        m, d, y = parts
    y = ("20" + y) if len(y) == 2 else y
    hm = time.split(" ")[0].replace(".", ":")
    fmt = "%H:%M:%S" if hm.count(":") == 2 else "%H:%M"
    if time.endswith(("AM", "PM")):
        fmt = fmt.replace("%H", "%I") + " %p"
    try:
        return datetime.strptime(f"{y}-{m}-{d} {time}", f"%Y-%m-%d {fmt}")
    except ValueError:
        return None


def parse_chat(raw: str, chat_id: str) -> Chat:
    lines = raw.translate(_INVISIBLE).replace("\r\n", "\n").split("\n")
    heads = [m for line in lines if (m := _LINE.match(line))]
    day_first = _day_first([m["date"] for m in heads])

    chat = Chat(chat_id)
    for line in lines:
        m = _LINE.match(line)
        if m:
            s = _SENDER.match(m["rest"])
            if not s:  # system line, e.g. "X created group"
                continue
            text = s["text"].strip()
            chat.messages.append(
                Message(
                    ts=_parse_ts(m["date"], m["time"], day_first),
                    sender=s["sender"].strip(),
                    text=text,
                    is_media=bool(_MEDIA.search(text)),
                    is_voice=bool(_VOICE.search(text)),
                )
            )
        elif chat.messages and line.strip():  # continuation of a multi-line message
            chat.messages[-1].text += "\n" + line.strip()

    chat.messages = [m for m in chat.messages if not _SKIP.search(m.text)]
    return chat


def read_zip(path: Path) -> list[Chat]:
    """Read chats from a zip, or a folder of zips / .txt files (nested zips included).

    Uses .txt files; falls back to .md only when there are no .txt files.
    """
    import io

    blobs: list[tuple[str, bytes]] = []

    def add(name: str, data: bytes) -> None:
        suffix = PurePosixPath(name).suffix.lower()
        if PurePosixPath(name).name.startswith(("._", ".")):
            return
        if suffix == ".zip":
            walk(zipfile.ZipFile(io.BytesIO(data)))
        elif suffix in (".txt", ".md"):
            blobs.append((suffix, data))

    def walk(zf: zipfile.ZipFile) -> None:
        for info in zf.infolist():
            if not info.is_dir():
                add(info.filename, zf.read(info))

    if path.is_dir():
        for f in sorted(path.rglob("*")):
            if f.is_file():
                add(f.name, f.read_bytes())
    else:
        with zipfile.ZipFile(path) as zf:
            walk(zf)

    txt = [b for ext, b in blobs if ext == ".txt"]
    chosen = txt or [b for ext, b in blobs if ext == ".md"]
    chats = []
    for i, b in enumerate(chosen, 1):
        chat = parse_chat(b.decode("utf-8", errors="replace"), f"chat_{i:04d}")
        if chat.messages:
            chats.append(chat)
    return chats


# ---------------------------------------------------------------- anonymising

_PATTERNS = [
    (re.compile(r"https?://\S+|www\.\S+", re.I), "<URL>"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"), "<EMAIL>"),
    (re.compile(r"\b\d{6}-?\d{2}-?\d{4}\b"), "<IC>"),
    (re.compile(r"(?<![\w<])\+?\d[\d\s-]{7,14}\d(?!\w)"), "<PHONE>"),
    # Plates: "WXY 1234", "VBA1234A", "wxy1234" (RM amounts excluded)
    (re.compile(r"\b(?!RM\b)[A-Z]{1,3} \d{1,4}(?: ?[A-Z])?\b"), "<PLATE>"),
    (re.compile(r"\b(?!rm)[A-Za-z]{1,3}\d{3,4}[A-Za-z]?\b", re.I), "<PLATE>"),
]


def anonymise(text: str, names: list[str]) -> str:
    for name in names:
        for token in re.findall(r"\w{3,}", name):
            text = re.sub(rf"\b{re.escape(token)}\b", "<NAME>", text, flags=re.I)
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    return text


# ---------------------------------------------------------------- analysis

_Q_WORDS = re.compile(
    r"\?|？|\b(what|how|when|where|why|can|could|do you|does|is it|are you|got|have|any|"
    r"price|how much|berapa|bila|boleh|ada|mana|apa|macam mana|bagaimana|kenapa|kah|ke)\b"
    r"|吗|么|几|多少|什么|怎么|哪|可以|有没有",
    re.IGNORECASE,
)
_MALAY = re.compile(
    r"\b(saya|boleh|tak|tidak|ada|bila|berapa|kereta|terima kasih|nak|dah|sudah|ini|itu|"
    r"esok|hari|bang|encik|tuan)\b",
    re.I,
)


def guess_lang(text: str) -> str:
    if re.search(r"[一-鿿]", text):
        return "zh"
    if _MALAY.search(text):
        return "ms"
    return "en"


def detect_owner(chats: list[Chat]) -> str:
    """The owner is the sender present in the most chats (ties: most messages)."""
    in_chats: Counter = Counter()
    total: Counter = Counter()
    for c in chats:
        for sender, n in c.senders.items():
            in_chats[sender] += 1
            total[sender] += n
    return max(in_chats, key=lambda s: (in_chats[s], total[s]))


@dataclass
class Turn:
    sender: str
    start: datetime | None
    end: datetime | None
    texts: list[str]
    media: int = 0
    voice: int = 0

    @property
    def text(self) -> str:
        return "\n".join(self.texts)


def to_turns(chat: Chat, merge_gap: timedelta = timedelta(minutes=30)) -> list[Turn]:
    """Merge back-to-back messages from the same sender into one turn."""
    turns: list[Turn] = []
    for m in chat.messages:
        last = turns[-1] if turns else None
        same = last and last.sender == m.sender
        close = same and (m.ts is None or last.end is None or m.ts - last.end <= merge_gap)
        if not close:
            last = Turn(m.sender, m.ts, m.ts, [])
            turns.append(last)
        last.end = m.ts or last.end
        if m.is_voice:
            last.voice += 1
        elif m.is_media:
            last.media += 1
        if m.text and not _MEDIA.search(m.text):
            last.texts.append(m.text)
    return turns


def build_eval_cases(
    chats: list[Chat], owner: str, max_wait: timedelta = timedelta(hours=24)
) -> list[dict]:
    cases = []
    for chat in chats:
        customers = [s for s in chat.senders if s != owner]
        # "#..." senders are placeholders from the database reader, not real names
        names = [s for s in [*customers, owner] if not s.startswith("#")]
        turns = to_turns(chat)
        for cur, nxt in zip(turns, turns[1:], strict=False):
            if cur.sender == owner or nxt.sender != owner:
                continue
            if not nxt.text.strip():
                continue
            if cur.end and nxt.start and nxt.start - cur.end > max_wait:
                continue
            q = anonymise(cur.text, names).strip()
            if len(q) < 3 and not cur.media:
                continue
            wait = (
                round((nxt.start - cur.end).total_seconds() / 60) if cur.end and nxt.start else None
            )
            cases.append(
                {
                    "chat_id": chat.chat_id,
                    "customer": q,
                    "customer_photos": cur.media,
                    "customer_voice_notes": cur.voice,
                    "owner_reply": anonymise(nxt.text, names).strip(),
                    "reply_wait_min": wait,
                    "lang": guess_lang(q),
                    "is_question": bool(_Q_WORDS.search(q)),
                    "date": cur.start.date().isoformat() if cur.start else None,
                }
            )
    return cases


def cluster_questions(cases: list[dict], distance: float = 0.75, cap: int = 4000) -> list[dict]:
    """Group similar customer questions with char n-gram TF-IDF (runs locally)."""
    from sklearn.cluster import AgglomerativeClustering
    from sklearn.feature_extraction.text import TfidfVectorizer

    qs = [c for c in cases if c["is_question"] and len(c["customer"]) <= 300][:cap]
    if len(qs) < 2:
        return []
    vec = TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 4), min_df=2, sublinear_tf=True)
    x = vec.fit_transform([c["customer"].lower() for c in qs]).toarray()
    labels = AgglomerativeClustering(
        n_clusters=None, metric="cosine", linkage="average", distance_threshold=distance
    ).fit_predict(x)

    groups: dict[int, list[dict]] = {}
    for label, case in zip(labels, qs, strict=True):
        groups.setdefault(int(label), []).append(case)

    out = []
    for members in sorted(groups.values(), key=len, reverse=True):
        if len(members) < 2:
            continue
        unique = list({c["customer"].lower(): c for c in members}.values())
        by_len = sorted(unique, key=lambda c: len(c["customer"]))
        out.append(
            {
                "size": len(members),
                "chats": len({c["chat_id"] for c in members}),
                "langs": dict(Counter(c["lang"] for c in members)),
                "examples": [c["customer"] for c in by_len[:5]],
                "owner_replies": [c["owner_reply"] for c in members[:3]],
            }
        )
    return out


# ---------------------------------------------------------------- output


def write_outputs(out: Path, cases: list[dict], clusters: list[dict]) -> None:
    out.mkdir(parents=True, exist_ok=True)
    with (out / "eval_cases.jsonl").open("w", encoding="utf-8") as f:
        for c in cases:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")

    with (out / "faq_candidates.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["rank", "size", "chats", "langs", "examples", "owner_replies"])
        for i, c in enumerate(clusters, 1):
            w.writerow(
                [
                    i,
                    c["size"],
                    c["chats"],
                    json.dumps(c["langs"]),
                    " || ".join(c["examples"]),
                    " || ".join(c["owner_replies"]),
                ]
            )

    lines = [
        "# FAQ candidates",
        "",
        "Clusters of similar customer questions, biggest first. "
        "Use these to write the FAQ list with your father. Anonymised; do not commit.",
        "",
    ]
    for i, c in enumerate(clusters, 1):
        lines += [f"## {i}. {c['size']} questions in {c['chats']} chats {c['langs']}", ""]
        lines += ["Customers asked:", ""] + [f"- {q!r}" for q in c["examples"]] + [""]
        lines += ["Owner replied:", ""] + [f"- {r!r}" for r in c["owner_replies"]] + [""]
    (out / "faq_candidates.md").write_text("\n".join(lines), encoding="utf-8")


def summary(chats: list[Chat], owner: str, cases: list[dict], clusters: list[dict]) -> str:
    owner_in = sum(owner in c.senders for c in chats)
    msgs = sum(len(c.messages) for c in chats)
    no_ts = sum(m.ts is None for c in chats for m in c.messages)
    multi = sum(len(c.senders) > 2 for c in chats)
    photos = sum(m.is_media and not m.is_voice for c in chats for m in c.messages)
    heard = sum(m.is_voice and not m.is_media for c in chats for m in c.messages)
    voice = sum(m.is_voice for c in chats for m in c.messages)
    waits = sorted(c["reply_wait_min"] for c in cases if c["reply_wait_min"] is not None)
    median = waits[len(waits) // 2] if waits else None
    return "\n".join(
        [
            f"chats parsed:            {len(chats)}",
            f"messages:                {msgs}  (timestamps unparsed: {no_ts})",
            f"owner found in:          {owner_in}/{len(chats)} chats",
            f"chats with >2 senders:   {multi}  (groups or mis-detected owner)",
            f"photos / voice notes:    {photos} / {voice}  (transcribed: {heard})",
            f"eval cases:              {len(cases)}  "
            f"(questions: {sum(c['is_question'] for c in cases)})",
            f"languages:               {dict(Counter(c['lang'] for c in cases))}",
            f"median owner reply wait: {median} min",
            f"FAQ clusters (size>=2):  {len(clusters)}  "
            f"(top sizes: {[c['size'] for c in clusters[:10]]})",
        ]
    )


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("zip", type=Path, help="zip, or folder of zips/.txt, of exported chats")
    p.add_argument("--owner", help="owner's sender name (default: auto-detect)")
    p.add_argument("--out", type=Path, help="output folder (default: <zip folder>/analysis)")
    p.add_argument("--distance", type=float, default=0.75, help="cluster cosine distance")
    p.add_argument("--since", help="msgstore.db only: skip messages before YYYY-MM-DD")
    p.add_argument(
        "--transcripts",
        type=Path,
        help="msgstore.db only: transcripts.jsonl from scripts.transcribe "
        "(default: <out>/transcripts.jsonl if it exists)",
    )
    args = p.parse_args()

    src = args.zip.expanduser()
    out = args.out or (src if src.is_dir() else src.parent) / "analysis"
    repo = Path(__file__).resolve().parents[1]
    if repo in out.resolve().parents or out.resolve() == repo:
        raise SystemExit("Refusing to write customer data inside the repo; use --out elsewhere.")

    if src.suffix == ".db":
        from scripts.chat_db import OWNER, load_transcripts, read_db

        tpath = args.transcripts or out / "transcripts.jsonl"
        transcripts = load_transcripts(tpath)
        chats = read_db(src, transcripts=transcripts, since=args.since)
        owner = OWNER
        print(f"transcripts used:        {len(transcripts)} (from {tpath})")
    else:
        chats = read_zip(src)
        owner = args.owner or detect_owner(chats)
    if not chats:
        raise SystemExit("No chats parsed. Check the input has WhatsApp chats.")
    cases = build_eval_cases(chats, owner)
    clusters = cluster_questions(cases, distance=args.distance)
    write_outputs(out, cases, clusters)

    print(summary(chats, owner, cases, clusters))
    print(f"\nowner sender name:       {owner!r}  <- check it; don't paste it to anyone")
    print(f"outputs in:              {out}")


if __name__ == "__main__":
    main()
