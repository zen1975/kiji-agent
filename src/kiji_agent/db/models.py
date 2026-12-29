"""企業 DB のファイルの形。JSON Schema（schemas/）はここから生成する。

事実（Fact）は、あとで QC がスクリプトで記事と照合する。そのため1件ごとに
id・文・照合に使う値・出典を持たせ、出典には確認日を持たせる。
"""

from __future__ import annotations

from datetime import date
from pathlib import PurePosixPath
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from kiji_agent.paths import KEY_PATTERN

ID_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,63}$"

FactCategory = Literal[
    "profile",  # 会社概要・沿革・理念・強み
    "service",  # サービス・商品・メニュー
    "pricing",  # 料金・費用
    "process",  # 流れ・期間
    "guarantee",  # 保証・アフター
    "case",  # 事例・お客様の声
    "faq",  # よくある質問
    "credential",  # 資格・許可・受賞
    "contact",  # 所在地・連絡先・営業時間
    "area",  # 対応地域
]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Source(_Strict):
    """事実の出典。公開ページの URL か、使う人が渡した資料（docs/ 以下のファイル）。"""

    id: str = Field(pattern=ID_PATTERN)
    kind: Literal["url", "document"]
    ref: str = Field(
        min_length=1, max_length=2000, description="URL、または企業ディレクトリの docs/ からの相対パス"
    )
    title: str = Field(default="", max_length=200)
    checked_at: date = Field(description="内容を確認した日")

    @model_validator(mode="after")
    def _check_ref(self) -> Self:
        if self.kind == "url":
            if not self.ref.startswith(("https://", "http://")):
                raise ValueError("kind=url の ref は http(s):// で始める")
        else:
            p = PurePosixPath(self.ref)
            if p.is_absolute() or ".." in p.parts:
                raise ValueError("kind=document の ref は docs/ からの相対パスにする（絶対パス・.. は不可）")
        return self


class Fact(_Strict):
    """出典のある事実1件。values は QC が記事中の数字・固有名詞と照合する値。"""

    id: str = Field(pattern=ID_PATTERN)
    category: FactCategory
    statement: str = Field(min_length=4, max_length=400, description="事実を1文で")
    values: list[str] = Field(
        default_factory=list, description="照合に使う数字・固有名詞。statement に含まれていること"
    )
    source: str = Field(pattern=ID_PATTERN, description="sources[].id")

    @model_validator(mode="after")
    def _values_in_statement(self) -> Self:
        for v in self.values:
            if not v or len(v) > 100:
                raise ValueError("values の各要素は1〜100字")
            if v not in self.statement:
                raise ValueError(f"values の {v!r} が statement に含まれていない")
        return self


class Person(_Strict):
    """記事の著者・監修者になる人。誰が書いたかを読者に示すために使う（実在の人の名前は本人の了承を得て載せる）。"""

    id: str = Field(pattern=ID_PATTERN)
    name: str = Field(min_length=1, max_length=60, description="本文に出す名前（表記のまま）")
    role: str = Field(min_length=1, max_length=80, description="肩書き・資格（例：一級建築士）")
    profile: str = Field(default="", max_length=300, description="経歴・担当（本文に出してよい範囲）")
    source: str = Field(pattern=ID_PATTERN, description="sources[].id（会社概要のページや取材シート）")


class Company(_Strict):
    """company.yaml"""

    schema_version: Literal[1] = 1
    key: str = Field(pattern=KEY_PATTERN)
    name: str = Field(min_length=1, max_length=120)
    site_url: str | None = Field(default=None, pattern=r"^https?://")
    industry: str = Field(min_length=1, max_length=60, description="業種（自由記述）")
    areas: list[str] = Field(default_factory=list, description="対応地域")
    services: list[str] = Field(default_factory=list, description="主なサービス名")
    sources: list[Source] = Field(min_length=1)
    facts: list[Fact] = Field(default_factory=list)
    people: list[Person] = Field(default_factory=list, description="記事の著者・監修者")

    @model_validator(mode="after")
    def _check_refs(self) -> Self:
        src_ids = [s.id for s in self.sources]
        if len(src_ids) != len(set(src_ids)):
            raise ValueError("sources[].id が重複している")
        fact_ids = [f.id for f in self.facts]
        if len(fact_ids) != len(set(fact_ids)):
            raise ValueError("facts[].id が重複している")
        known = set(src_ids)
        missing = sorted({f.source for f in self.facts} - known)
        if missing:
            raise ValueError(f"facts[].source が sources に無い: {', '.join(missing)}")
        pids = [p.id for p in self.people]
        if len(pids) != len(set(pids)):
            raise ValueError("people[].id が重複している")
        missing = sorted({p.source for p in self.people} - known)
        if missing:
            raise ValueError(f"people[].source が sources に無い: {', '.join(missing)}")
        return self


OriginalKind = Literal["case", "voice", "opinion", "method", "data", "local"]
EXPERIENCE_KINDS = ("case", "voice", "opinion", "method")

# 種類ごとに必ず書く項目（originals.yaml）
REQUIRED_BY_KIND: dict[str, tuple[str, ...]] = {
    "case": ("situation", "action", "result"),
    "voice": ("quote", "speaker"),
    "opinion": ("claim", "reason", "speaker"),
    "method": ("claim", "reason"),
    "data": ("claim", "basis"),
    "local": ("claim", "reason"),
}
TEXT_FIELDS = ("situation", "action", "result", "claim", "reason", "basis", "quote", "speaker")


class OriginalItem(_Strict):
    """独自のネタ1件。上位ページが書けない、この会社の一次情報。"""

    id: str = Field(pattern=ID_PATTERN)
    kind: OriginalKind = Field(
        description=(
            "case=事例 voice=お客様の声 opinion=担当者の見解 method=自社のやり方 "
            "data=自社のデータ local=地域の事情"
        )
    )
    title: str = Field(min_length=2, max_length=120)
    topics: list[str] = Field(default_factory=list, description="結びつく話題の語（KW との照合に使う）")
    situation: str = Field(default="", max_length=600, description="case：お客様の状況・困りごと")
    action: str = Field(default="", max_length=600, description="case：会社がしたこと")
    result: str = Field(default="", max_length=600, description="case：結果")
    claim: str = Field(default="", max_length=600, description="opinion/method/data/local：言いたいこと")
    reason: str = Field(default="", max_length=600, description="opinion/method/local：そう言える理由")
    basis: str = Field(default="", max_length=400, description="data：集計の範囲・期間・件数")
    quote: str = Field(default="", max_length=600, description="voice：お客様の言葉")
    speaker: str = Field(
        default="", max_length=120, description="voice/opinion：話した人（匿名の属性・役職）"
    )
    consent: bool = Field(default=False, description="voice・お客様の事例：掲載の同意を得ている")
    values: list[str] = Field(
        default_factory=list, description="照合に使う数字・固有名詞（本文の表記のまま）"
    )
    source: str = Field(
        pattern=ID_PATTERN, description="company.yaml の sources[].id（取材メモは docs/ の資料）"
    )

    def text(self) -> str:
        return "\n".join(getattr(self, f) for f in TEXT_FIELDS if getattr(self, f))

    @model_validator(mode="after")
    def _check_kind(self) -> Self:
        missing = [f for f in REQUIRED_BY_KIND[self.kind] if not getattr(self, f)]
        if missing:
            raise ValueError(f"kind={self.kind} に必要な項目が無い: {', '.join(missing)}")
        if self.kind == "voice" and not self.consent:
            raise ValueError("お客様の声（voice）は掲載の同意（consent: true）が必要")
        body = self.text()
        for v in self.values:
            if not v or len(v) > 100:
                raise ValueError("values の各要素は1〜100字")
            if v not in body:
                raise ValueError(f"values の {v!r} が本文の項目に含まれていない")
        return self


class Originals(_Strict):
    """originals.yaml：独自のネタの一覧。お客様の話を含むので、使う人が承認する。"""

    schema_version: Literal[1] = 1
    approved: bool = Field(
        default=False, description="使う人が中身を確かめたら true にする（エージェントは付けない）"
    )
    items: list[OriginalItem] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique(self) -> Self:
        ids = [i.id for i in self.items]
        if len(ids) != len(set(ids)):
            raise ValueError("items[].id が重複している")
        return self


class NgTerm(_Strict):
    term: str = Field(min_length=1, max_length=60)
    reason: str = Field(default="", max_length=200)


class Cta(_Strict):
    text: str = Field(min_length=1, max_length=200)
    url: str = Field(pattern=r"^https?://")


class WritingOverrides(_Strict):
    """文章規則の企業ごとの上書き。指定しない項目は既定値（config/defaults）を使う。"""

    title_min: int | None = Field(default=None, ge=1, le=200)
    title_max: int | None = Field(default=None, ge=1, le=200)
    min_chars: int | None = Field(default=None, ge=0, le=100000)
    forbidden_tags: list[str] | None = None
    override: dict[str, Any] = Field(
        default_factory=dict,
        description="writing.yaml と同じ形で、この企業だけ置き換える項目（例: {faq: {required: false}}）",
    )

    @model_validator(mode="after")
    def _check_range(self) -> Self:
        if self.title_min is not None and self.title_max is not None and self.title_min > self.title_max:
            raise ValueError("title_min が title_max より大きい")
        return self


class Rules(_Strict):
    """rules.yaml：企業ごとの禁止事項・規制・CTA・文章規則の上書き。"""

    schema_version: Literal[1] = 1
    ng_terms: list[NgTerm] = Field(default_factory=list, description="本文に出してはいけない語")
    ng_topics: list[str] = Field(default_factory=list, description="扱わない商品・話題（KW 選定でも使う）")
    regulations: list[str] = Field(default_factory=list, description="業種の規制（医療広告ガイドラインなど）")
    other_brands: list[str] = Field(default_factory=list, description="混ぜてはいけない他社名・他社ブランド")
    required_terms: list[str] = Field(
        default_factory=list, description="記事に入れてほしいと企業が指定した語（QC では参考として数える）"
    )
    cta: Cta | None = None
    writing: WritingOverrides = Field(default_factory=WritingOverrides)
