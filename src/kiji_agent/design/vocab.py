"""上位ページから共起語（多くのページが使う語）の表を作る。数えるだけで、判断はしない。

- 名詞だけを数える（動詞・形容詞は活用で形が変わり、本文との照合が合わないため）。
- 名詞の連なりは1語の複合語にまとめる（「浴室リフォーム」）。複合語を作る語も別に数える。
- 上位ページの半数以上が使い、合計3回以上出る語だけを残す。
- ナビ・部品・機能語（defaults/stopwords.txt）と、ひらがなだけ・英数字だけの語は外す。
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from functools import cache
from importlib import resources
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from kiji_agent.db.extract import main_content, text_of

MIN_PAGE_CHARS = 400  # これより短い本文のページは使わない（画面を JavaScript で描くページなど）
MIN_USED_BY = 50.0  # 上位ページのうち、この割合（%）以上が使う語だけ
MIN_HITS = 3
MAX_COMPOUND = 6
MAX_WORD = 9
VOCAB_CAP = 300

_DROP_POS1 = ("代名詞", "非自立", "数", "副詞可能", "接尾")
_SUFFIX = "接尾"  # 「補助＋金」「給湯＋器」は前の名詞につなげる（単独では数えない）
_HIRA = re.compile(r"[\u3040-\u309Fー]+")
_KATA = re.compile(r"[\u30A0-\u30FFー]+")
_ASCII = re.compile(r"[A-Za-z0-9._\-]+")
_SYMBOL = re.compile(r"[^\w\u3040-\u30FF\u4E00-\u9FFF]")


class VocabRow(BaseModel):
    word: str
    hits: int
    used_by: float  # 上位ページのうち使っている割合（%）


@cache
def _tokenizer() -> Any:
    from janome.tokenizer import Tokenizer

    return Tokenizer()


def load_stopwords(workspace: Path | None = None) -> frozenset[str]:
    text = resources.files("kiji_agent").joinpath("defaults/stopwords.txt").read_text("utf-8")
    lines = text.splitlines()
    if workspace is not None and (workspace / "config" / "stopwords.txt").is_file():
        lines += (workspace / "config" / "stopwords.txt").read_text("utf-8").splitlines()
    return frozenset(s.strip() for s in lines if s.strip() and not s.startswith("#"))


def normalize(text: str) -> str:
    """数え上げ用：NFKC・小文字・空白なし。記事側も同じ形にして比べる。"""
    return re.sub(r"\s", "", unicodedata.normalize("NFKC", text)).lower()


def page_text(html: str) -> tuple[str, str]:
    title, body = main_content(html, drop_related=True)
    return title, text_of(body)


def _ok(word: str, stop: frozenset[str]) -> bool:
    if len(word) < 2 or len(word) > MAX_WORD or word in stop:
        return False
    if _HIRA.fullmatch(word) or _ASCII.fullmatch(word) or _SYMBOL.search(word):
        return False
    return not re.search(r"\d", word)


def words_of(text: str, stop: frozenset[str]) -> set[str]:
    """ページに出る語（複合語と、それを作る語）。"""
    found: set[str] = set()
    run: list[str] = []

    def flush() -> None:
        if len(run) > 1:
            w = "".join(run)
            if _ok(w, stop):
                found.add(w)
        run.clear()

    for t in _tokenizer().tokenize(unicodedata.normalize("NFKC", text)):
        pos = t.part_of_speech.split(",")
        surface = t.surface
        if pos[0] == "名詞" and pos[1] == _SUFFIX and run:
            run.append(surface)
            flush()
            continue
        if pos[0] == "名詞" and pos[1] not in _DROP_POS1:
            if _ok(surface, stop):
                found.add(surface)
            run.append(surface)
            if len("".join(run)) >= MAX_COMPOUND:
                flush()
            continue
        flush()
    flush()
    return found


def build(texts: list[str], stop: frozenset[str]) -> list[VocabRow]:
    """texts は使うページの本文。"""
    n = len(texts)
    if n == 0:
        return []
    norm = [normalize(t) for t in texts]
    seen: Counter[str] = Counter()
    for t in texts:
        seen.update(words_of(t, stop))
    kana = {w for w in seen if _KATA.fullmatch(w)}
    fragments = {w for w in kana if len(w) <= 4 and any(w != k and w in k for k in kana)}
    rows: list[VocabRow] = []
    for w in seen:
        if w in fragments:
            continue
        key = w.lower()
        per = [t.count(key) for t in norm]
        hits = sum(per)
        used_by = round(sum(1 for c in per if c) / n * 100, 1)
        if used_by >= MIN_USED_BY and hits >= MIN_HITS:
            rows.append(VocabRow(word=w, hits=hits, used_by=used_by))
    rows.sort(key=lambda r: (-(r.hits * len(r.word) * r.used_by), r.word))
    rows = rows[:VOCAB_CAP]
    rows.sort(key=lambda r: (-r.used_by, -r.hits, r.word))
    return rows
