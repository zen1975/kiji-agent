"""候補 KW の機械的な絞り込みと、他社名・商圏外の地名などの混入検査。

ここは「疑いを理由つきで示す」まで。選ぶ・外すの判断はエージェントが keywords.yaml に書く。
"""

from __future__ import annotations

import re
import unicodedata
from functools import cache
from importlib import resources
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from kiji_agent.kw.models import Candidate, Competition, Idea, canon

_PLACES = re.compile(
    r"(北海道|札幌|青森|岩手|盛岡|宮城|仙台|秋田|山形|福島|茨城|水戸|栃木|宇都宮|群馬|前橋|埼玉|千葉|"
    r"東京|新宿|渋谷|池袋|品川|銀座|神奈川|横浜|川崎|相模原|新潟|富山|石川|金沢|福井|山梨|甲府|長野|"
    r"岐阜|静岡|浜松|愛知|名古屋|三重|滋賀|大津|京都|大阪|梅田|難波|堺|兵庫|神戸|姫路|奈良|和歌山|"
    r"鳥取|島根|松江|岡山|広島|山口|徳島|香川|高松|愛媛|松山|高知|福岡|博多|天神|北九州|佐賀|長崎|"
    r"熊本|大分|宮崎|鹿児島|沖縄|那覇)"
)
PLACES = _PLACES


def _all_competition() -> list[Competition]:
    return ["LOW", "MEDIUM", "HIGH", "UNKNOWN"]


class FilterConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    volume_min: int = Field(default=100, ge=0)
    volume_max: int = Field(default=5000, ge=0)
    competition_allowed: list[Competition] = Field(default_factory=_all_competition)
    max_candidates: int = Field(default=60, ge=1, le=1000)
    blacklist: list[str] = Field(default_factory=list)
    whitelist: list[str] = Field(default_factory=list)
    known_names: dict[str, list[str]] = Field(default_factory=dict)
    katakana_ok: list[str] = Field(default_factory=list)
    latin_ok: list[str] = Field(default_factory=list)


def load_config(override: Path | None = None) -> FilterConfig:
    base: dict[str, Any] = yaml.safe_load(
        resources.files("kiji_agent").joinpath("defaults/keywords.yaml").read_text(encoding="utf-8")
    )
    if override is not None and override.is_file():
        base.update(yaml.safe_load(override.read_text(encoding="utf-8")) or {})
    return FilterConfig.model_validate(base)


@cache
def _tokenizer() -> Any:
    from janome.tokenizer import Tokenizer  # 読み込みが重いので使うときだけ

    return Tokenizer()


def _norm(s: str) -> str:
    return unicodedata.normalize("NFKC", s).lower()


class Context(BaseModel):
    """混入検査の材料。自社名・対応地域・自社の文章（会社が実際に使っている語）。"""

    own_names: list[str] = Field(default_factory=list)
    areas: list[str] = Field(default_factory=list)
    corpus: str = ""
    other_brands: list[str] = Field(default_factory=list)
    ng_words: list[str] = Field(default_factory=list, description="rules.yaml の ng_topics と ng_terms")


def _in_context(word: str, ctx: Context) -> bool:
    w = _norm(word)
    return any(w in _norm(x) for x in [*ctx.own_names, *ctx.areas]) or w in _norm(ctx.corpus)


def _known_name_hits(kw: str, cfg: FilterConfig, ctx: Context) -> list[str]:
    out = []
    k = _norm(kw)
    for label, names in cfg.known_names.items():
        out += [f"{label}: {n}" for n in names if _norm(n) in k and not _in_context(n, ctx)]
    out += [f"他社名（rules.yaml）: {b}" for b in ctx.other_brands if _norm(b) in k]
    return out


def _unknown_katakana(w: str, ok: set[str], ctx: Context) -> bool:
    if len(w) < 4 or not re.fullmatch(r"[ァ-ヴー]+", w) or _in_context(w, ctx):
        return False
    return not any(o in _norm(w) for o in ok)


def _token_hits(kw: str, cfg: FilterConfig, ctx: Context) -> list[str]:
    out = []
    ok = {_norm(x) for x in cfg.katakana_ok}
    for t in _tokenizer().tokenize(kw):
        w: str = t.surface
        if w.isascii():
            continue  # 英字は brand_check の英字の判定で見る
        pos = t.part_of_speech.split(",")
        if pos[0] == "名詞" and len(pos) > 2 and pos[1] == "固有名詞" and pos[2] in ("組織", "人名"):
            if not _in_context(w, ctx) and _norm(w) not in ok:
                out.append(f"固有名詞（{pos[2]}）: {w}")
        elif _unknown_katakana(w, ok, ctx):
            out.append(f"自社の文章に無いカタカナ語: {w}")
    return out


def brand_check(kw: str, cfg: FilterConfig, ctx: Context) -> list[str]:
    """他社名・作品名・商圏外の地名・見慣れない固有名詞の疑いを理由つきで返す。空なら疑いなし。"""
    out = _known_name_hits(kw, cfg, ctx)
    out += [f"商圏外の地名: {m}" for m in _PLACES.findall(kw) if not _in_context(m, ctx)]
    latin_ok = {_norm(x) for x in cfg.latin_ok}
    for w in re.findall(r"[A-Za-z][A-Za-z0-9.]*", unicodedata.normalize("NFKC", kw)):
        if _norm(w) not in latin_ok and not _in_context(w, ctx):
            out.append(f"英字の語: {w}")
    out += _token_hits(kw, cfg, ctx)
    return sorted(set(out))


def _drop_reason(idea: Idea, cfg: FilterConfig, ctx: Context) -> str | None:
    k = _norm(idea.keyword)
    for w in cfg.blacklist:
        if _norm(w) in k:
            return f"除外語: {w}"
    for w in ctx.ng_words:
        if _norm(w) in k:
            return f"扱わない話題・語（rules.yaml）: {w}"
    if idea.volume is not None and idea.volume < cfg.volume_min:
        return f"検索数が少ない（{idea.volume} < {cfg.volume_min}）"
    if idea.volume is not None and idea.volume > cfg.volume_max:
        return f"検索数が多すぎる（{idea.volume} > {cfg.volume_max}）"
    if idea.competition not in cfg.competition_allowed:
        return f"競合性が対象外（{idea.competition}）"
    return None


def _chars(kw: str) -> str:
    return "".join(sorted(_norm(kw).replace(" ", "")))


def build_candidates(
    ideas: list[Idea], cfg: FilterConfig, ctx: Context, used: set[str]
) -> tuple[list[Candidate], dict[str, int]]:
    """候補を絞って並べる。返り値は (keywords.yaml に入れる候補, 外した理由ごとの件数)。

    used は workspace の全社の履歴（canon 済み）。会社をまたいでも同じ KW は使わない。
    """
    dropped: dict[str, int] = {}
    seen: set[str] = set()
    seen_chars: set[str] = set()
    kept: list[tuple[int, int, Candidate]] = []
    center = (cfg.volume_min + cfg.volume_max) / 2
    used_chars = {"".join(sorted(u.replace(" ", ""))) for u in used}
    for idea in ideas:
        c = canon(idea.keyword)
        if c in seen:
            dropped["同じ KW の重複"] = dropped.get("同じ KW の重複", 0) + 1
            continue
        seen.add(c)
        why = "使用済み（kw_history）" if (c in used or _chars(idea.keyword) in used_chars) else None
        why = why or _drop_reason(idea, cfg, ctx)
        if why is None and _chars(idea.keyword) in seen_chars:
            why = "語順・表記違いの重複"
        seen_chars.add(_chars(idea.keyword))
        if why:
            key = why.split("（")[0].split(":")[0]
            dropped[key] = dropped.get(key, 0) + 1
            continue
        cand = Candidate(
            keyword=idea.keyword,
            seed=idea.seed,
            volume=idea.volume,
            volume_range=idea.volume_range,
            competition=idea.competition,
            auto_reasons=brand_check(idea.keyword, cfg, ctx),
        )
        score = sum(1 for w in cfg.whitelist if _norm(w) in _norm(idea.keyword))
        distance = int(abs((idea.volume or 0) - center))
        kept.append((-score, distance, cand))
    kept.sort(key=lambda x: (x[0], x[1]))
    return [c for _, _, c in kept[: cfg.max_candidates]], dropped
