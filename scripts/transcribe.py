"""Transcribe WhatsApp voice notes locally with Whisper (mlx-whisper, Apple Silicon).

Audio never leaves this Mac. Results are appended to <out>/transcripts.jsonl as
{"file", "text", "lang", "seconds", "variant"}, so the run can be stopped (Ctrl-C)
and resumed: files already in the cache are skipped. Newest voice notes go first.
If a file appears more than once in the cache, the last row wins.

Variants (--variant / --compare):
  turbo         whisper-large-v3-turbo (fast)
  large         whisper-large-v3 (slower, better on Chinese and mixed speech)
  turbo+my      turbo, plus a Malaysian Chinese prompt when the note is Chinese
  large+my      large, plus the same prompt

Usage:
  uv run --group transcribe python -m scripts.transcribe DB VOICE --since 2024-01-01
  ... --limit 20                        # quick test on the 20 newest
  ... --estimate                        # print the workload, then stop
  ... --redo-lang zh,yue --limit 30 --compare turbo,large,large+my
                                        # side-by-side compare.md on 30 Chinese notes
  ... --redo-lang zh,yue --variant large+my
                                        # redo every Chinese note with the winner
"""

from __future__ import annotations

import argparse
import json
import re
import time
from pathlib import Path

from scripts.chat_db import voice_files

MODELS = {
    "turbo": "mlx-community/whisper-large-v3-turbo",
    "large": "mlx-community/whisper-large-v3-mlx",
}
CHINESE = {"zh", "yue"}

# Steers Whisper towards workshop words and Malaysian code-switching. Kept as a word
# list, not sentences: sentence-style prompts made Whisper invent "吗?" and repeat
# phrases. Words come from Gladys's annotated compare.md (Dec 2026):
#   镜子 heard as 金子/净纸/车金, tinted as 顶特, send as 送/先, settle as set, 做么 as 什么.
MY_ZH_PROMPT = (
    "马来西亚华语，修车厂：镜子、车镜、后视镜、tinted、喷漆、板金、保单、"
    "保险、claim、本钱、send给你、settle、做么、拿车、Myvi、Axia、Bezza、X50、"
    "workshop、boss、lah、lor。"
)

# Known mis-hearings that survive the prompt, fixed after transcription
# (from Gladys's annotated compare.md / compare-2.md). Only add a pair when the
# wrong form is never right in this shop's chats.
CORRECTIONS = {
    "tinter": "tinted",
    "Tinter": "tinted",
    "tintor": "tinted",
    "顶特": "tinted",
    "set掉": "settle掉",
}


def apply_corrections(text: str) -> str:
    for wrong, right in CORRECTIONS.items():
        text = text.replace(wrong, right)
    return text


# Whisper has no Hokkien; Hokkien notes come out as mixed-script gibberish.
# Hokkien support is a Day 2 item (see the project schedule).
_ODD_SCRIPT = re.compile(r"[\u0400-\u04ff\uac00-\ud7af\u3040-\u30ff\u0590-\u06ff]")
LOW_CONFIDENCE = -1.0  # mean avg_logprob over segments


def _t2s(text: str) -> str:
    """Traditional -> simplified Chinese (OpenCC, local)."""
    import opencc

    global _CONVERTER
    if _CONVERTER is None:
        _CONVERTER = opencc.OpenCC("t2s")
    return _CONVERTER.convert(text)


_CONVERTER = None


def quality_flags(result: dict) -> dict:
    """Flags that mark a transcript as unreliable (e.g. Hokkien)."""
    segs = result.get("segments") or []
    logprob = sum(s.get("avg_logprob", 0) for s in segs) / len(segs) if segs else None
    text = result.get("text", "")
    flags = {
        "avg_logprob": round(logprob, 3) if logprob is not None else None,
        "suspect": bool(_ODD_SCRIPT.search(text))
        or (logprob is not None and logprob < LOW_CONFIDENCE),
    }
    return flags


def index_disk(voice_dir: Path) -> dict[str, Path]:
    return {p.name: p for p in voice_dir.rglob("*.opus")}


def read_cache(cache: Path) -> dict[str, dict]:
    """{file: latest row} from transcripts.jsonl."""
    rows: dict[str, dict] = {}
    if cache.exists():
        for line in cache.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                rows[row["file"]] = row
    return rows


def parse_variant(name: str) -> tuple[str, bool]:
    base, _, extra = name.partition("+")
    if base not in MODELS or extra not in ("", "my"):
        raise SystemExit(f"Unknown variant {name!r}. Use one of: turbo, large, turbo+my, large+my")
    return MODELS[base], extra == "my"


def transcribe_one(path: Path, variant: str) -> dict:
    """Run one variant. With +my, a Chinese note is re-run with the prompt."""
    import mlx_whisper  # imported late: heavy, Apple Silicon only

    model, use_prompt = parse_variant(variant)
    try:
        r = mlx_whisper.transcribe(str(path), path_or_hf_repo=model)
        if use_prompt and r.get("language") in CHINESE:
            r = mlx_whisper.transcribe(
                str(path),
                path_or_hf_repo=model,
                language=r["language"],
                initial_prompt=MY_ZH_PROMPT,
                condition_on_previous_text=False,  # stops repeated phrases
            )
        text = r["text"].strip()
        if r.get("language") in CHINESE:
            text = apply_corrections(_t2s(text))
        return {"text": text, "lang": r.get("language"), **quality_flags(r)}
    except Exception as e:  # corrupt/empty file: record and move on
        return {"text": "", "lang": None, "error": type(e).__name__}


def run_compare(todo, on_disk, variants: list[str], out: Path) -> None:
    """Write compare.md with every variant's text per file. The cache is not touched."""
    results: dict[str, dict[str, dict]] = {}
    for v in variants:  # one model at a time, so each loads once
        start = time.time()
        results[v] = {name: transcribe_one(on_disk[name], v) for name, _ in todo}
        print(f"{v}: {(time.time() - start) / max(len(todo), 1):.1f}s per note", flush=True)

    lines = [
        "# Transcription comparison",
        "",
        "Listen to each note, then mark which variant is closest. Do not commit or share.",
        "",
    ]
    for i, (name, secs) in enumerate(todo, 1):
        lines += [f"## {i}. {name} ({secs}s)", ""]
        for v in variants:
            r = results[v][name]
            flag = " ⚠ suspect" if r.get("suspect") else ""
            lines.append(f"- **{v}** [{r['lang']}]{flag}: {r['text'] or '(empty)'}")
        lines.append("")
    path, n = out / "compare.md", 1
    while path.exists():  # never overwrite an annotated comparison
        n += 1
        path = out / f"compare-{n}.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    print(f"comparison in:       {path}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("db", type=Path, help="decrypted msgstore.db")
    p.add_argument("voice", type=Path, help="folder with the .opus voice notes")
    p.add_argument("--out", type=Path, help="output folder (default: <db folder>/analysis)")
    p.add_argument("--since", help="only voice notes on/after YYYY-MM-DD")
    p.add_argument("--limit", type=int, help="stop after N notes")
    p.add_argument("--variant", default="turbo", help="turbo | large | turbo+my | large+my")
    p.add_argument(
        "--redo-lang",
        help="redo notes already in the cache with these detected languages, e.g. zh,yue",
    )
    p.add_argument("--compare", help="comma-separated variants; writes compare.md only")
    p.add_argument("--estimate", action="store_true", help="print the workload and stop")
    args = p.parse_args()
    parse_variant(args.variant)  # fail fast on a typo

    db, voice = args.db.expanduser(), args.voice.expanduser()
    out = (args.out or db.parent / "analysis").expanduser()
    repo = Path(__file__).resolve().parents[1]
    if repo in out.resolve().parents or out.resolve() == repo:
        raise SystemExit("Refusing to write customer data inside the repo; use --out elsewhere.")
    out.mkdir(parents=True, exist_ok=True)
    cache = out / "transcripts.jsonl"

    done = read_cache(cache)
    on_disk = index_disk(voice)
    wanted = voice_files(db, args.since)
    if args.redo_lang:
        langs = set(args.redo_lang.split(","))
        todo = [
            (f, d)
            for f, d in wanted
            if f in on_disk
            and f in done
            and done[f].get("lang") in langs
            # a real redo skips notes already redone with this variant, so it can run in
            # chunks (--limit) and resume; --compare never writes, so it keeps them all
            and (args.compare or done[f].get("variant") != args.variant)
        ]
    else:
        todo = [(f, d) for f, d in wanted if f in on_disk and f not in done]
    if args.limit:
        todo = todo[: args.limit]
    hours = sum(d for _, d in todo) / 3600

    print(f"voice notes in db:   {len(wanted)}")
    print(f"found on disk:       {sum(f in on_disk for f, _ in wanted)}")
    print(f"already transcribed: {sum(f in done for f, _ in wanted)}")
    langs_seen: dict[str, int] = {}
    for f, _ in wanted:
        if f in done:
            lang = str(done[f].get("lang"))
            langs_seen[lang] = langs_seen.get(lang, 0) + 1
    print(f"languages so far:    {langs_seen}")
    print(f"to do now:           {len(todo)}  (~{hours:.1f} h of audio)")
    if args.estimate or not todo:
        return

    if args.compare:
        variants = args.compare.split(",")
        for v in variants:
            parse_variant(v)
        run_compare(todo, on_disk, variants, out)
        return

    start = time.time()
    with cache.open("a", encoding="utf-8") as f:
        for i, (name, secs) in enumerate(todo, 1):
            row = {"file": name, **transcribe_one(on_disk[name], args.variant)}
            row |= {"seconds": secs, "variant": args.variant}
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            f.flush()
            if i % 25 == 0 or i == len(todo):
                rate = (time.time() - start) / i
                eta = rate * (len(todo) - i) / 3600
                print(f"{i}/{len(todo)} done, {rate:.1f}s each, ~{eta:.1f} h left", flush=True)

    print(f"transcripts in:      {cache}")


if __name__ == "__main__":
    main()
