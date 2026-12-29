"""保存したページから RAG の3層を作る（すべて規則ベースで、毎回同じ結果になる）。

- 第1層 style_profile.json：既存記事の文体（です/ます率・段落・強調・見出し）
- 第2層 knowledge.json：ページから拾った「事実になりそうな文」（出典 URL つきの候補）
- 第3層 article_index.json：既存記事の見出し単位の索引（手本と内部リンクの候補）

第2層は候補であって確定した事実ではない。確定した事実は company.yaml の facts に、
エージェントが出典を確かめて書く。
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

from pydantic import BaseModel, Field

from kiji_agent.db.extract import flatten_by_headings, main_content, sections, soup_of, split_sentences

# ── 第1層：文体 ───────────────────────────────

_DESU_MASU = re.compile(r"(です|ます|ました|ません|でしょう|ましょう|ください)[。！？!?]?$")
_DA_DEARU = re.compile(r"(だ|である|であった|ではない|だろう)[。！？!?]?$")
_QUESTION = re.compile(r"[？?]$")


class StyleProfile(BaseModel):
    article_count: int = 0
    sentence_count: int = 0
    desu_masu_ratio: float = 0.0
    da_dearu_ratio: float = 0.0
    question_ratio: float = 0.0
    avg_paragraph_chars: float = 0.0
    avg_sentences_per_paragraph: float = 0.0
    avg_h2: float = 0.0
    avg_h3_per_h2: float = 0.0
    strong_per_1000_chars: float = 0.0
    avg_strong_chars: float = 0.0
    avg_chars: float = 0.0
    has_summary_ratio: float = Field(default=0.0, description="末尾に「まとめ」見出しがある記事の割合")
    frequent_endings: list[str] = Field(default_factory=list)


@dataclass
class _ArticleStats:
    sentences: list[str]
    paragraphs: list[str]
    h2: int
    h3: int
    strongs: list[str]
    chars: int
    has_summary: bool


def _article_stats(html: str) -> _ArticleStats:
    soup = soup_of(main_content(html)[1])
    text = soup.get_text("\n", strip=True)
    h2s = [h.get_text(strip=True) for h in soup.find_all("h2")]
    return _ArticleStats(
        sentences=split_sentences(text),
        paragraphs=[t for p in soup.find_all("p") if (t := p.get_text(strip=True))],
        h2=len(h2s),
        h3=len(soup.find_all("h3")),
        strongs=[t for s in soup.find_all("strong") if (t := s.get_text(strip=True))],
        chars=len(text),
        has_summary=any("まとめ" in h for h in h2s[-2:]),
    )


def _mean(xs: Iterable[float]) -> float:
    vals = list(xs)
    return round(sum(vals) / len(vals), 3) if vals else 0.0


def build_style_profile(articles_html: list[str]) -> StyleProfile:
    stats = [_article_stats(h) for h in articles_html]
    sents = [s for st in stats for s in st.sentences]
    paras = [p for st in stats for p in st.paragraphs]
    n = len(sents) or 1
    total_chars = sum(st.chars for st in stats)
    endings = Counter(re.sub(r"[。！？!?\s]+$", "", s)[-4:] for s in sents if len(s) >= 8)
    h2_total = sum(st.h2 for st in stats)
    strongs = [s for st in stats for s in st.strongs]
    return StyleProfile(
        article_count=len(stats),
        sentence_count=len(sents),
        desu_masu_ratio=round(sum(1 for s in sents if _DESU_MASU.search(s)) / n, 3),
        da_dearu_ratio=round(sum(1 for s in sents if _DA_DEARU.search(s)) / n, 3),
        question_ratio=round(sum(1 for s in sents if _QUESTION.search(s)) / n, 3),
        avg_paragraph_chars=_mean(len(p) for p in paras),
        avg_sentences_per_paragraph=_mean(len(split_sentences(p)) or 1 for p in paras),
        avg_h2=_mean(st.h2 for st in stats),
        avg_h3_per_h2=round(sum(st.h3 for st in stats) / h2_total, 3) if h2_total else 0.0,
        strong_per_1000_chars=round(len(strongs) / total_chars * 1000, 3) if total_chars else 0.0,
        avg_strong_chars=_mean(len(s) for s in strongs),
        avg_chars=_mean(st.chars for st in stats),
        has_summary_ratio=_mean(1.0 if st.has_summary else 0.0 for st in stats),
        frequent_endings=[e for e, c in endings.most_common(10) if c >= 2],
    )


# ── 第2層：事実の候補 ─────────────────────────

CATEGORY_HINTS: dict[str, tuple[str, ...]] = {
    "profile": (
        "会社概要",
        "強み",
        "特徴",
        "理念",
        "選ばれる理由",
        "こだわり",
        "沿革",
        "創業",
        "設立",
        "代表",
    ),
    "service": ("サービス", "メニュー", "プラン", "コース", "取り扱い", "商品", "対応"),
    "pricing": ("料金", "費用", "価格", "円", "見積", "税込", "税別"),
    "process": ("流れ", "手順", "ステップ", "期間", "工期", "日数", "ご相談から"),
    "guarantee": ("保証", "アフター", "点検", "メンテナンス", "サポート"),
    "case": ("事例", "実績", "お客様の声", "ビフォー", "アフター"),
    "faq": ("よくある質問", "Q&A", "FAQ", "質問"),
    "credential": ("資格", "認定", "許可", "免許", "登録", "受賞"),
    "contact": ("所在地", "住所", "アクセス", "電話", "営業時間", "定休日", "受付時間"),
    "area": ("対応エリア", "対応地域", "施工エリア", "エリア"),
}

# 自社の具体を含む文（数字・単位・資格・保証など）を事実の候補にする
_CONCRETE = re.compile(
    r"\d\s*(?:円|万|％|%|分|時間|時|日|年|名|人|回|件|社|店|棟|台|畳|㎡|坪|級)"
    r"|資格|認定|許可|保証|無料|定休日|営業時間|対応エリア|創業|設立"
)
_NOT_SENTENCE = re.compile(r"[▼▲■□◆●]|・.*・.*・|https?://|^\s*[0-9.]+\s")
_IS_QUESTION = re.compile(r"[?？]$|ますか[。]?$|ですか[。]?$|でしょうか[。]?$")
_CITED = re.compile(r"出典|より抜粋|参照|引用")


class KnowledgeChunk(BaseModel):
    id: str
    url: str
    title: str
    heading: str
    category: str
    text: str
    candidates: list[str] = Field(default_factory=list, description="事実になりそうな文（要確認）")


class Knowledge(BaseModel):
    chunks: list[KnowledgeChunk] = Field(default_factory=list)


def classify(heading: str, text: str) -> str:
    scores = {
        cat: sum((heading + text).count(w) + 2 * heading.count(w) for w in words)
        for cat, words in CATEGORY_HINTS.items()
    }
    best = max(scores, key=lambda c: scores[c])
    return best if scores[best] > 0 else "other"


def fact_candidates(text: str, limit: int = 15) -> list[str]:
    """文として成立していて、自社の具体を含む文だけを拾う。設問・引用・記号の羅列は除く。"""
    out: list[str] = []
    for s in split_sentences(text, min_len=10):
        if len(s) > 160 or _NOT_SENTENCE.search(s) or _IS_QUESTION.search(s) or _CITED.search(s):
            continue
        if _CONCRETE.search(s) and s not in out:
            out.append(s)
        if len(out) >= limit:
            break
    return out


def build_knowledge(pages: list[tuple[str, str, str]]) -> Knowledge:
    """pages は (url, title, html)。"""
    chunks: list[KnowledgeChunk] = []
    for url, title, html in pages:
        _, body = main_content(html)
        secs = sections(body)
        if len(secs) <= 1:
            secs = sections(flatten_by_headings(body)) or secs
        for heading, text in secs:
            if len(text) < 30:
                continue
            chunks.append(
                KnowledgeChunk(
                    id=f"k{len(chunks):04d}",
                    url=url,
                    title=title,
                    heading=heading[:120],
                    category=classify(heading, text),
                    text=text[:4000],
                    candidates=fact_candidates(text),
                )
            )
    return Knowledge(chunks=chunks)


# ── 第3層：記事の索引 ─────────────────────────


class IndexChunk(BaseModel):
    id: str
    url: str
    title: str
    heading: str
    text: str


class ArticleIndex(BaseModel):
    chunks: list[IndexChunk] = Field(default_factory=list)


def build_article_index(articles: list[tuple[str, str, str]]) -> ArticleIndex:
    chunks: list[IndexChunk] = []
    for url, title, html in articles:
        for heading, text in sections(main_content(html)[1]):
            if len(text) >= 20:
                chunks.append(
                    IndexChunk(
                        id=f"a{len(chunks):04d}",
                        url=url,
                        title=title,
                        heading=heading[:120],
                        text=text[:3000],
                    )
                )
    return ArticleIndex(chunks=chunks)


_TOKEN = re.compile(r"[\u4E00-\u9FFF\u3040-\u309F\u30A0-\u30FF]{2,}|[A-Za-z0-9]{2,}")


def tokens(text: str) -> list[str]:
    """形態素解析を使わない簡易の分割（語＋長い語の2字組）。"""
    words = _TOKEN.findall(text)
    return words + [w[i : i + 2] for w in words if len(w) >= 4 for i in range(len(w) - 1)]


def search(index: ArticleIndex, query: str, top_k: int = 5) -> list[tuple[IndexChunk, float]]:
    """TF-IDF のコサイン類似度で、クエリに近い見出しを返す。"""
    docs = [Counter(tokens(c.heading + "\n" + c.text)) for c in index.chunks]
    df: Counter[str] = Counter()
    for d in docs:
        df.update(d.keys())
    n = len(docs) or 1
    idf = {t: math.log((1 + n) / (1 + f)) + 1 for t, f in df.items()}

    def vec(c: Counter[str]) -> dict[str, float]:
        total = sum(c.values()) or 1
        return {t: v / total * idf.get(t, 0.0) for t, v in c.items()}

    q = vec(Counter(tokens(query)))
    qn = math.sqrt(sum(v * v for v in q.values())) or 1.0
    scored: list[tuple[IndexChunk, float]] = []
    for chunk, d in zip(index.chunks, docs, strict=True):
        dv = vec(d)
        dot = sum(w * dv.get(t, 0.0) for t, w in q.items())
        if dot > 0:
            dn = math.sqrt(sum(v * v for v in dv.values())) or 1.0
            scored.append((chunk, round(dot / (qn * dn), 4)))
    scored.sort(key=lambda x: -x[1])
    return scored[:top_k]
