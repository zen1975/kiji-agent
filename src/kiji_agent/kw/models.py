"""KW まわりのファイルの形（seeds.yaml・keywords.yaml・kw_history.jsonl・候補 JSON）。

人の承認点（工程2・3の終わり）は approved で表す。承認されていないファイルは次の工程の道具が受け付けない。
"""

from __future__ import annotations

import re
import unicodedata
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

Competition = Literal["LOW", "MEDIUM", "HIGH", "UNKNOWN"]
IdeaSource = Literal["csv", "sample"]
Status = Literal["pending", "selected", "rejected"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


def canon(kw: str) -> str:
    """重複判定用の形。全角半角・大小・空白・語順の違いを吸収する。"""
    s = unicodedata.normalize("NFKC", kw).lower().strip()
    return " ".join(sorted(t for t in re.split(r"\s+", s) if t))


class Seed(_Strict):
    keyword: str = Field(min_length=1, max_length=80)
    reason: str = Field(min_length=1, max_length=300, description="この会社の基本 KW にする理由")


class Seeds(_Strict):
    """seeds.yaml"""

    schema_version: Literal[1] = 1
    approved: bool = Field(default=False, description="使う人が承認したら true（エージェントは書き換えない）")
    seeds: list[Seed] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def _unique(self) -> Self:
        keys = [canon(s.keyword) for s in self.seeds]
        if len(keys) != len(set(keys)):
            raise ValueError("seeds に同じ KW が重複している")
        return self


class Idea(_Strict):
    """キーワードプランナーの候補1件。"""

    keyword: str = Field(min_length=1, max_length=120)
    seed: str = Field(default="", max_length=80)
    volume: int | None = Field(
        default=None, ge=0, description="月間平均検索数（Google の概数）。幅表示なら下限"
    )
    volume_range: str = Field(
        default="", max_length=40, description="幅で表示されていたときの原文（例: 1K – 10K）"
    )
    competition: Competition = "UNKNOWN"
    competition_index: int | None = Field(default=None, ge=0, le=100)
    source: IdeaSource


class Candidate(_Strict):
    keyword: str = Field(min_length=1, max_length=120)
    seed: str = ""
    volume: int | None = None
    volume_range: str = ""
    competition: Competition = "UNKNOWN"
    status: Status = "pending"
    auto_reasons: list[str] = Field(default_factory=list, description="道具が付けた除外・注意の理由")
    reason: str = Field(default="", max_length=400, description="エージェントが選んだ・外した理由")


class Keywords(_Strict):
    """keywords.yaml"""

    schema_version: Literal[1] = 1
    approved: bool = Field(default=False, description="使う人が承認したら true（エージェントは書き換えない）")
    candidates: list[Candidate] = Field(default_factory=list)


class HistoryEntry(_Strict):
    """kw_history.jsonl の1行。"""

    keyword: str
    company: str
    used_at: str = Field(description="YYYY-MM-DD")
    note: str = ""
