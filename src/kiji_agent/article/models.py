"""工程4・5のファイルの形（plan.yaml と article.json）。"""

from __future__ import annotations

import re
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from kiji_agent.db.models import ID_PATTERN

_DIR_BAD = re.compile(r"[/\\\x00-\x1f]")


class InvalidKeywordError(ValueError):
    """KW がディレクトリ名にできない。"""


def article_dirname(keyword: str) -> str:
    """KW から記事ディレクトリの名前を作る（空白は _ に）。"""
    name = re.sub(r"\s+", "_", keyword.strip())
    if not name or len(name) > 80 or _DIR_BAD.search(name) or name in (".", "..") or name.startswith("."):
        raise InvalidKeywordError(f"KW をディレクトリ名にできない: {keyword!r}")
    return name


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Claim(_Strict):
    """企業 DB に無い数字を本文で使うときの出典（一般的な相場・制度など）。"""

    text: str = Field(min_length=1, max_length=200, description="本文中の表記のまま（例：100万円前後）")
    source: str = Field(pattern=r"^https?://", max_length=2000, description="確かめた公開ページの URL")
    source_name: str = Field(
        default="",
        max_length=100,
        description="本文に書く出典の名前（例：国土交通省「住宅リフォームの調査」）。数字と同じ段落に書く",
    )


class Section(_Strict):
    h2: str = Field(min_length=1, max_length=120)
    h3: list[str] = Field(default_factory=list)
    points: list[str] = Field(default_factory=list, description="この見出しで書く話題")
    facts: list[str] = Field(default_factory=list, description="使う事実の id（company.yaml）")


class OriginalTopic(_Strict):
    """上位ページが扱っていない、この会社だから書ける話題。"""

    topic: str = Field(min_length=1, max_length=200)
    originals: list[str] = Field(
        default_factory=list, description="根拠にする独自のネタの id（originals.yaml）"
    )
    facts: list[str] = Field(default_factory=list, description="根拠にする事実の id（company.yaml）")

    @model_validator(mode="after")
    def _has_basis(self) -> Self:
        if not self.originals and not self.facts:
            raise ValueError("originals か facts のどちらかに根拠の id を書く")
        return self


class Solution(_Strict):
    """記事の解決策。根拠は必ず独自のネタにする（生成 AI に引用される一次情報にするため）。"""

    problem: str = Field(min_length=4, max_length=300, description="読者が困っていること")
    answer: str = Field(min_length=10, max_length=300, description="記事の結論を1〜2文。導入文に先に書く")
    h2: str = Field(min_length=1, max_length=120, description="解決策を書く見出し（sections のどれか）")
    originals: list[str] = Field(min_length=1, description="解決策の根拠にする独自のネタの id")


class Plan(_Strict):
    """plan.yaml：エージェントが design.json を読んで決める構成。"""

    keyword: str = Field(min_length=1, max_length=80)
    title: str = Field(min_length=1, max_length=120, description="タイトル案")
    meta_description: str = Field(default="", max_length=300, description="メタ説明の案")
    reader: str = Field(min_length=1, max_length=400, description="想定する読者と検索の意図")
    sections: list[Section] = Field(min_length=1)
    faq: list[str] = Field(default_factory=list, description="よくある質問（質問文）")
    solution: Solution | None = Field(default=None, description="解決策（既定で必須）")
    original_topics: list[OriginalTopic] = Field(
        default_factory=list,
        description="上位ページに無い独自の話題（design.json の original_candidates から）",
    )
    internal_links: list[str] = Field(default_factory=list, description="入れる内部リンクの URL")
    author: str | None = Field(
        default=None, pattern=ID_PATTERN, description="著者（company.yaml の people の id）"
    )
    supervisor: str | None = Field(
        default=None, pattern=ID_PATTERN, description="監修者（company.yaml の people の id・任意）"
    )


class Article(_Strict):
    """article.json：執筆の成果物。"""

    keyword: str = Field(min_length=1, max_length=80)
    title: str = Field(min_length=1, max_length=120)
    slug: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=100)
    meta_description: str = Field(min_length=1, max_length=300)
    html: str = Field(min_length=1, max_length=200_000)
    facts_used: list[str] = Field(default_factory=list, description="本文で使った事実の id")
    originals_used: list[str] = Field(default_factory=list, description="本文で使った独自のネタの id")
    author: str = Field(
        default="", description="著者（company.yaml の people の id）。名前と肩書きを本文に書く"
    )
    supervisor: str = Field(default="", description="監修者（people の id・任意）。名前と肩書きを本文に書く")
    claims: list[Claim] = Field(default_factory=list)

    @model_validator(mode="after")
    def _ids(self) -> Self:
        for f in [*self.facts_used, *self.originals_used]:
            if not re.fullmatch(ID_PATTERN, f):
                raise ValueError(f"facts_used・originals_used の id の形が違う: {f!r}")
        return self
