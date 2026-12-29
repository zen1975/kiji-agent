"""選んだ KW と、同じ会社の既存記事との関係（新規・子記事・差し替え）を決める。

- 主題が近い既存記事が無い → 新規
- 近い記事があり、KW がそれをさらに絞っている／検索意図が違う → 子記事
  （親記事へのリンクが必須・親の見出しと重ねない）
- 近い記事があり、言い換えにすぎない → 差し替え（新しく書かず、既存記事を直す候補）
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field

SIM_PARENT = 0.35  # これ以上なら主題が近い（親の候補）
SIM_BODY_MAX = 0.45  # 子記事の本文が親とこれ以上似ていたら書き分けが足りない
SIM_HEADING = 0.7  # 親の見出しとこれ以上似た見出しは重なり
SUBJECT_COVERAGE = 0.8  # KW の主題の2字組のうち、タイトルに含まれていなければならない割合
COVERAGE_WEIGHT = 0.6  # タイトルとの比較は語が多いぶん当たりやすいので割り引く（KW が全部入って 0.6）

_INTENT = re.compile(
    r"(費用|相場|価格|値段|料金|メリット|デメリット|後悔|失敗|寿命|補助金|助成金|選び方|比較|設置|撤去|"
    r"メンテ|手入れ|掃除|口コミ|評判|注意|必要|とは|いくら|保証|事例|方法|手順|種類|効果|期間|工期|流れ|"
    r"準備|おすすめ|違い|初心者|コツ|diy|自分で|時期|タイミング)",
    re.I,
)


class Parent(BaseModel):
    url: str
    title: str
    keyword: str = Field(default="", description="その記事の KW（workspace で書いた記事だけ分かる）")
    headings: list[str] = Field(default_factory=list)


class Relation(BaseModel):
    verdict: Literal["新規", "子記事", "差し替え"]
    reason: str
    similarity: float = 0.0
    parent: Parent | None = None


def norm(s: str) -> str:
    return re.sub(r"[\s　・/｜|]+", "", s or "").lower()


def _bigrams(s: str) -> set[str]:
    t = norm(s)
    return {t[i : i + 2] for i in range(len(t) - 1)} or {t}


def similarity(a: str, b: str) -> float:
    """文字の2字組の Jaccard 係数（KW どうし・見出しどうし）。"""
    x, y = _bigrams(a), _bigrams(b)
    return len(x & y) / len(x | y) if x and y else 0.0


def coverage(keyword: str, title: str) -> float:
    """KW の2字組のうち、タイトルに含まれる割合（短い KW と長いタイトルを比べる）。"""
    x = _bigrams(keyword)
    return len(x & _bigrams(title)) / len(x) if x else 0.0


def _intents(s: str) -> set[str]:
    return {m.group(0).lower() for m in _INTENT.finditer(s or "")}


def subject(s: str) -> str:
    """KW から検索意図の語（費用・やり方など）を除いた主題。"""
    return norm(_INTENT.sub("", s or ""))


def score(keyword: str, p: Parent) -> float:
    """主題の近さ：KW どうしなら Jaccard、タイトルなら KW の含まれる割合（低めに見る）。"""
    by_kw = similarity(keyword, p.keyword) if p.keyword else 0.0
    # タイトルと比べるときは、KW の主題（意図の語を除いた部分）がほぼそのまま入っていることを条件にする
    # （「浴室リフォーム 費用」と「キッチンリフォームの費用」を近いとみなさないため）
    subj = subject(keyword)
    by_title = 0.0
    if subj and coverage(subj, p.title) >= SUBJECT_COVERAGE:
        by_title = coverage(keyword, p.title) * COVERAGE_WEIGHT
    return max(by_kw, by_title)


def child_reason(keyword: str, parent: Parent) -> str | None:
    pk = parent.keyword or parent.title
    a, b = norm(keyword), norm(parent.keyword)
    if b and b in a and len(a) > len(b):
        return "親の主題をさらに絞っている"
    mine, theirs = _intents(keyword), _intents(pk)
    if mine - theirs:
        return f"検索意図が違う（{'・'.join(sorted(mine - theirs))}）"
    return None


def classify(keyword: str, existing: list[Parent]) -> Relation:
    """existing は同じ会社の既存記事（読み取り済みの記事と、workspace で書いた記事）。"""
    best: Parent | None = None
    top = 0.0
    for p in existing:
        s = score(keyword, p)
        if s > top:
            best, top = p, s
    if best is None or top < SIM_PARENT:
        return Relation(verdict="新規", reason="主題の近い既存記事が無い", similarity=round(top, 3))
    if (
        not _intents(keyword)
        and _intents(best.keyword or best.title)
        and subject(keyword) in subject(best.keyword or best.title)
    ):
        return Relation(
            verdict="新規",
            reason="既存記事より広い主題（既存記事の親にあたる）。既存記事へのリンクを入れる",
            similarity=round(top, 3),
            parent=None,
        )
    why = child_reason(keyword, best)
    if why is None:
        return Relation(
            verdict="差し替え",
            reason="既存記事の言い換えにとどまる。新しく書かず既存記事を直すか、KW を選び直す",
            similarity=round(top, 3),
            parent=best,
        )
    return Relation(verdict="子記事", reason=why, similarity=round(top, 3), parent=best)


def overlapping_headings(headings: list[str], parent_headings: list[str]) -> list[str]:
    return [h for h in headings if any(similarity(h, ph) >= SIM_HEADING for ph in parent_headings)]
