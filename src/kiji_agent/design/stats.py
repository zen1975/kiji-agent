"""上位ページの数え上げ：ページごとの構造の値と、その「適正範囲」、共起語の網羅率・頻度、価格の表記など。

適正範囲は、上位ページの値から最大と最小を1つずつ除き（5ページ以上のとき）、平均 ± 標準偏差とする。
検索上位のページがどのくらいの分量・構造で書いているかを、そのまま記事の物差しにするため。
"""

from __future__ import annotations

import re
import statistics
from collections import Counter
from functools import cache
from typing import Any
from urllib.parse import urlparse

from pydantic import BaseModel, Field

from kiji_agent.db.extract import main_content, soup_of, text_of
from kiji_agent.design.vocab import VocabRow, normalize, words_of
from kiji_agent.qc import text as qtext

# 構造の値の名前（記事側の QC でも同じ名前で比べる）
MEASURES = {
    "body_chars": "本文の文字数",
    "unique_words": "本文のユニーク単語数",
    "title_chars": "タイトルの文字数",
    "meta_chars": "メタ説明の文字数",
    "h2_count": "H2 の数",
    "h2_avg_chars": "H2 の平均文字数",
    "h3_count": "H3 の数",
    "h4_count": "H4 の数",
    "strong_count": "強調（strong/b）の数",
    "table_count": "表の数",
    "internal_links": "サイト内へのリンク数",
    "external_links": "サイト外へのリンク数",
}


class Band(BaseModel):
    low: float
    high: float
    median: float
    values: list[float] = Field(default_factory=list)


@cache
def _tok() -> Any:
    from janome.tokenizer import Tokenizer

    return Tokenizer()


def unique_words(text: str) -> int:
    """名詞・動詞・形容詞の基本形の種類数。"""
    seen: set[str] = set()
    for t in _tok().tokenize(text):
        pos = t.part_of_speech.split(",")[0]
        if pos in ("名詞", "動詞", "形容詞"):
            seen.add(t.base_form if t.base_form != "*" else t.surface)
    return len(seen)


def measure_html(full_html: str, url: str = "", body_html: str | None = None) -> dict[str, float]:
    """ページ（または記事）の構造の値。body_html を渡すと本文はそちらで数える（記事側）。"""
    soup = soup_of(full_html)
    title = soup.title.get_text(strip=True) if soup.title else ""
    meta = soup.find("meta", attrs={"name": "description"})
    meta_text = meta.get("content", "") if meta else ""
    body = body_html if body_html is not None else main_content(full_html, drop_related=True)[1]
    b = soup_of(body)
    text = text_of(body)
    host = urlparse(url).netloc
    internal = external = 0
    for a in b.find_all("a"):
        href = a.get("href")
        if not isinstance(href, str) or not href.startswith(("http://", "https://", "/")):
            continue
        if href.startswith("/") or urlparse(href).netloc == host:
            internal += 1
        else:
            external += 1
    h2 = [h.get_text(strip=True) for h in b.find_all("h2")]
    return {
        "body_chars": float(len(qtext.compact(text))),
        "unique_words": float(unique_words(text)),
        "title_chars": float(len(title)),
        "meta_chars": float(len(meta_text if isinstance(meta_text, str) else "")),
        "h2_count": float(len(h2)),
        "h2_avg_chars": round(sum(map(len, h2)) / len(h2), 1) if h2 else 0.0,
        "h3_count": float(len(b.find_all("h3"))),
        "h4_count": float(len(b.find_all("h4"))),
        "strong_count": float(len(b.find_all(["strong", "b"]))),
        "table_count": float(len(b.find_all("table"))),
        "internal_links": float(internal),
        "external_links": float(external),
    }


def band(values: list[float]) -> Band:
    vs = sorted(values)
    core = vs[1:-1] if len(vs) >= 5 else vs
    mean = statistics.fmean(core) if core else 0.0
    sd = statistics.pstdev(core) if len(core) > 1 else 0.0
    return Band(
        low=round(max(0.0, mean - sd), 1),
        high=round(mean + sd, 1),
        median=round(statistics.median(vs), 1) if vs else 0.0,
        values=vs,
    )


def bands(pages: list[dict[str, float]]) -> dict[str, Band]:
    return {k: band([p[k] for p in pages]) for k in MEASURES}


# ── 共起語の網羅率・頻度 ─────────────────────────

HIGH_USED_BY = 80.0
MID_USED_BY = (50.0, 90.0)


def coverage(rows: list[VocabRow], text: str) -> tuple[float | None, float | None]:
    """(高頻度の語の網羅率, 中頻度の語の網羅率)。高頻度＝上位ページの80%以上が使う語、中頻度＝50〜90%。"""
    nt = normalize(text)

    def rate(ws: list[VocabRow]) -> float | None:
        if not ws:
            return None
        return round(100 * sum(1 for r in ws if r.word.lower() in nt) / len(ws), 1)

    hi = rate([r for r in rows if r.used_by >= HIGH_USED_BY])
    mid = rate([r for r in rows if MID_USED_BY[0] <= r.used_by < MID_USED_BY[1]])
    return hi, mid


def shares(rows: list[VocabRow], texts: list[str]) -> dict[str, float]:
    """語ごとの出現割合（％）＝ 上位ページ全体での 出現回数 × 語の長さ ÷ 総文字数。"""
    norm = [normalize(t) for t in texts]
    total = sum(len(t) for t in norm) or 1
    return {r.word: round(r.hits * len(r.word) / total * 100, 4) for r in rows}


def attainment(rows: list[VocabRow], share: dict[str, float], text: str) -> float:
    """頻度の達成度：語ごとに min(1, 自分の割合 ÷ 上位ページの割合) を、使用割合で重みづけした平均（％）。"""
    nt = normalize(text)
    total = len(nt) or 1
    num = den = 0.0
    for r in rows:
        s = share.get(r.word, 0.0)
        if s <= 0:
            continue
        ours = nt.count(r.word.lower()) * len(r.word) / total * 100
        w = r.used_by / 100
        num += w * min(1.0, ours / s)
        den += w
    return round(num / den * 100, 1) if den else 0.0


def targets(
    rows: list[VocabRow], share: dict[str, float], body_chars: int, ratio: float
) -> list[dict[str, Any]]:
    """本文で使う語と、回数の目安（上位ページの割合 × 本文の長さ × ratio）。上位24語。"""
    out = []
    for r in sorted(rows, key=lambda x: -share.get(x.word, 0.0)):
        n = round(share.get(r.word, 0.0) / 100 * body_chars / len(r.word) * ratio)
        if n >= 2:
            out.append({"word": r.word, "count": min(n, 40), "used_by": r.used_by})
        if len(out) >= 24:
            break
    return out


# ── 見出し・タイトルの候補語、価格の表記 ─────────────────


def candidate_words(
    per_page: list[list[str]], stop: frozenset[str], min_pages: int = 2
) -> list[dict[str, Any]]:
    """ページごとの文字列（見出し・タイトル）から、min_pages 以上のページが使う語。"""
    counts: Counter[str] = Counter()
    for strings in per_page:
        ws: set[str] = set()
        for s in strings:
            ws |= words_of(s, stop)
        counts.update(ws)
    return [{"word": w, "pages": n} for w, n in counts.most_common(40) if n >= min_pages]


def page_prices(text: str) -> set[str]:
    return qtext.checkable_numbers(text)["金額"]


def common_prices(
    texts: list[str], min_pages: int = 3, urls: list[str] | None = None
) -> list[dict[str, Any]]:
    """min_pages 以上の上位ページに出てくる金額の表記（一般的な相場として書くときの材料）。
    urls を渡すと、その金額が載っているページの URL も返す（claims の出典に使う）。"""
    where: dict[str, list[int]] = {}
    for i, t in enumerate(texts):
        for p in page_prices(t):
            where.setdefault(p, []).append(i)
    out = []
    for p, idx in sorted(where.items(), key=lambda x: (-len(x[1]), x[0])):
        if len(idx) >= min_pages:
            row: dict[str, Any] = {"price": p, "pages": len(idx)}
            if urls is not None:
                row["urls"] = [urls[i] for i in idx]
                row["context"] = _price_context(texts[idx[0]], p)
            out.append(row)
    return out


def _price_context(text: str, price: str) -> str:
    """その金額が出てくる説明の文（何の金額かを見るため。外部の文章）。"""
    digits = re.sub(r"\D", "", price)
    sents = [
        re.sub(r"\s+", " ", s).strip() for line in text.splitlines() for s in re.split(r"(?<=[。！？])", line)
    ]
    hits = [s for s in sents if price in s or (digits and digits in re.sub(r"\D", "", s) and "円" in s)]
    # 見出し・目次・タイトルより、句点で終わる説明の文を選ぶ（何の金額かが分かるもの）
    prose = [s for s in hits if s.endswith("。") and len(s) >= 15]
    best = prose[0] if prose else (hits[0] if hits else "")
    return best[:80]


_NUM = re.compile(r"\d")


def novel_words(statement: str, page_norm: list[str], stop: frozenset[str], exclude: set[str]) -> list[str]:
    """事実の文のうち、どの上位ページにも出てこない語（会社ならではの話題の手がかり）。"""
    out = []
    for w in sorted(words_of(statement, stop)):
        if w in exclude or _NUM.search(w):
            continue
        key = w.lower()
        if not any(key in p for p in page_norm):
            out.append(w)
    return out


# ── 独自性 ─────────────────────────────────


def unique_share(
    text: str, others_norm: list[str], stop: frozenset[str], exclude: set[str]
) -> tuple[float, list[str]]:
    """本文の語のうち、どの比較相手（上位ページ）にも出てこない語が占める文字の割合（％）と、その語。

    exclude（社名・KW の語など）は数えない。社名を繰り返して数字を上げることを防ぐため。
    """
    nt = normalize(text)
    if not nt:
        return 0.0, []
    ex = {e.lower() for e in exclude}
    own = [
        w
        for w in words_of(text, stop)
        if w.lower() not in ex
        and not any(w.lower() in e for e in ex)
        and not any(w.lower() in o for o in others_norm)
    ]
    # 長い語の中に含まれる短い語は二重に数えない
    own = [w for w in own if not any(w != v and w in v for v in own)]
    mass = sum(nt.count(w.lower()) * len(w) for w in own)
    return round(min(100.0, mass / len(nt) * 100), 1), sorted(
        own, key=lambda w: -nt.count(w.lower()) * len(w)
    )


def novel_words_set(
    statement: str, page_norm: list[str], stop: frozenset[str], exclude: set[str]
) -> set[str]:
    return set(novel_words(statement, page_norm, stop, exclude))
