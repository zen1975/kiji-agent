"""公開してはいけない語がリポジトリに入っていないかを調べる。

使い方:
    FORBIDDEN_WORDS_FILE=/path/to/words.txt python scripts/forbidden_check.py [--release]

- 語の一覧（1行1語、# で始まる行は注釈）はこのリポジトリに置かない。環境変数で外から渡す。
- 調べる対象は「コミットされうるファイル」すべて（追跡中 + .gitignore で除外されていない新規）。
- 一覧とは別に、メールアドレスと電話番号の形も調べる。架空用の形（example ドメイン、000 で始まる番号）は許す。
- --release を付けると、一覧が渡されていない場合も失敗にする（公開前の最終検査用）。
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+\.)+[A-Za-z]{2,}")
ALLOWED_EMAIL_DOMAINS = ("example.com", "example.org", "example.net", "example.jp", "noreply.github.com")
PHONE = re.compile(r"(?<!\d)0\d{1,4}-\d{1,4}-\d{3,4}(?!\d)")
ALLOWED_PHONE_PREFIX = "000"
SKIP_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".lock")


def candidate_files() -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],  # noqa: S607
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [ROOT / line for line in out.splitlines() if line and not line.endswith(SKIP_SUFFIXES)]


def load_words(path: Path) -> list[str]:
    words = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        w = raw.strip()
        if w and not w.startswith("#"):
            words.append(w)
    return words


def compile_words(words: list[str]) -> list[tuple[str, re.Pattern[str]]]:
    """英数字だけの語は単語単位（前後が英数字でない）で、それ以外は部分一致で照合する。"""
    out = []
    for w in words:
        esc = re.escape(w.lower())
        if w.isascii():
            out.append((w, re.compile(rf"(?<![a-z0-9]){esc}(?![a-z0-9])")))
        else:
            out.append((w, re.compile(esc)))
    return out


def scan_line(line: str, matchers: list[tuple[str, re.Pattern[str]]]) -> list[str]:
    hits = []
    low = line.lower()
    for word, pat in matchers:
        if pat.search(low):
            hits.append(f"語「{word}」")
    for m in EMAIL.finditer(line):
        if not m.group(0).lower().endswith(ALLOWED_EMAIL_DOMAINS):
            hits.append(f"メール「{m.group(0)}」")
    for m in PHONE.finditer(line):
        if not m.group(0).startswith(ALLOWED_PHONE_PREFIX):
            hits.append(f"電話番号「{m.group(0)}」")
    return hits


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--release", action="store_true", help="語の一覧が無ければ失敗にする")
    args = ap.parse_args()

    env = os.environ.get("FORBIDDEN_WORDS_FILE", "")
    words: list[str] = []
    if env and Path(env).is_file():
        words = load_words(Path(env))
    elif args.release:
        print("FORBIDDEN_WORDS_FILE が渡されていません（--release では必須）", file=sys.stderr)
        return 1
    else:
        print("注意: FORBIDDEN_WORDS_FILE なし。メールと電話番号の形だけ調べます", file=sys.stderr)

    this_file = Path(__file__).resolve()
    matchers = compile_words(words)
    found = 0
    for f in candidate_files():
        if f.resolve() == this_file or not f.is_file():
            continue
        try:
            text = f.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for no, line in enumerate(text.splitlines(), 1):
            for hit in scan_line(line, matchers):
                found += 1
                print(f"{f.relative_to(ROOT)}:{no}: {hit}")
    print(f"禁止語の検査: 語 {len(words)} 件で照合、該当 {found} 件", file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
