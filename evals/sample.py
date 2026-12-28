"""Pick a balanced eval set from eval_cases.jsonl (made by scripts.chat_analysis).

Runs locally; prints counts only. Output stays outside the repo.

Usage:
  uv run python -m evals.sample ~/Desktop/wa-data/analysis/eval_cases.jsonl
  ... --n 100 --mix zh=40,ms=35,en=25 --seed 1
"""

from __future__ import annotations

import argparse
import json
import random
import re
from collections import Counter
from pathlib import Path

_CJK = re.compile(r"[\u4e00-\u9fff]")
# Broader than chat_analysis.guess_lang: short Manglish/Malay often has none of its words.
_MALAY = re.compile(
    r"\b(saya|boleh|tak|tidak|ada|bila|berapa|kereta|terima kasih|nak|dah|sudah|ini|itu|"
    r"esok|hari|bang|encik|tuan|bos|lah|kat|dekat|pukul|mana|apa|macam|tu|ni|ke|kan|"
    r"sikit|jumpa|ambil|hantar|siap|cermin|insurans|lori|minggu|pagi|petang|malam)\b",
    re.I,
)
# Owner replies too short to judge against (just acknowledgements).
_TRIVIAL = re.compile(
    r"^\s*(ok+|okay|k|ya|yes|ya bos|好|好的|嗯|👍|🙏|ok bos|noted|tq|thanks?)\W*$", re.I
)


def lang(text: str) -> str:
    if _CJK.search(text):
        return "zh"
    if _MALAY.search(text):
        return "ms"
    return "en"


def usable(case: dict) -> bool:
    q, a = case.get("customer", ""), case.get("owner_reply", "")
    return case.get("is_question") and 8 <= len(q) <= 400 and len(a) >= 4 and not _TRIVIAL.match(a)


def sample(cases: list[dict], n: int, mix: dict[str, float], seed: int) -> list[dict]:
    rng = random.Random(seed)  # noqa: S311 - sampling, not crypto
    by_lang: dict[str, list[dict]] = {}
    for c in cases:
        if usable(c):
            by_lang.setdefault(lang(c["customer"]), []).append(c)
    total = sum(mix.values())
    picked: list[dict] = []
    for code, share in mix.items():
        pool = by_lang.get(code, [])
        k = min(len(pool), round(n * share / total))
        picked += [{**c, "lang": code} for c in rng.sample(pool, k)]
    rng.shuffle(picked)
    for i, c in enumerate(picked, 1):
        c["case_id"] = f"case_{i:03d}"
    return picked


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("cases", type=Path, help="eval_cases.jsonl")
    p.add_argument("--n", type=int, default=100)
    p.add_argument("--mix", default="zh=40,ms=35,en=25", help="language shares")
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--out", type=Path, help="default: <cases folder>/evals/sample.jsonl")
    args = p.parse_args()

    src = args.cases.expanduser()
    out = (args.out or src.parent / "evals" / "sample.jsonl").expanduser()
    repo = Path(__file__).resolve().parents[1]
    if repo in out.resolve().parents:
        raise SystemExit("Refusing to write customer data inside the repo; use --out elsewhere.")

    cases = [json.loads(x) for x in src.read_text(encoding="utf-8").splitlines() if x.strip()]
    mix = {k: float(v) for k, v in (pair.split("=") for pair in args.mix.split(","))}
    picked = sample(cases, args.n, mix, args.seed)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        "".join(json.dumps(c, ensure_ascii=False) + "\n" for c in picked), encoding="utf-8"
    )

    usable_counts = Counter(lang(c["customer"]) for c in cases if usable(c))
    print(f"cases in:        {len(cases)}  (usable: {sum(usable_counts.values())})")
    print(f"usable by lang:  {dict(usable_counts)}")
    print(f"picked:          {len(picked)}  {dict(Counter(c['lang'] for c in picked))}")
    print(f"written to:      {out}")


if __name__ == "__main__":
    main()
