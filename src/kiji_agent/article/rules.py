"""実際に使う文章規則（既定値 ＋ workspace の上書き ＋ 企業の rules.yaml）。"""

from __future__ import annotations

import copy
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

from kiji_agent.db.models import Rules

# 安全のため、設定に関係なく本文に入れてはいけないタグ
ALWAYS_FORBIDDEN = ("script", "style", "iframe", "object", "embed", "form", "input", "h1", "link", "meta")


def _merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in over.items():
        if k not in out:
            raise ValueError(f"writing.yaml に無い項目: {k}")
        out[k] = _merge(out[k], v) if isinstance(out[k], dict) and isinstance(v, dict) else v
    return out


def defaults() -> dict[str, Any]:
    text = resources.files("kiji_agent").joinpath("defaults/writing.yaml").read_text("utf-8")
    data: dict[str, Any] = yaml.safe_load(text)
    return data


def effective(rules: Rules, workspace: Path) -> dict[str, Any]:
    w = defaults()
    over = workspace / "config" / "writing.yaml"
    if over.is_file():
        w = _merge(w, yaml.safe_load(over.read_text("utf-8")) or {})
    o = rules.writing
    if o.override:
        w = _merge(w, o.override)
    if o.title_min is not None:
        w["title"]["min_chars"] = o.title_min
    if o.title_max is not None:
        w["title"]["max_chars"] = o.title_max
    if o.min_chars is not None:
        w["body"]["min_chars"] = o.min_chars
    if o.forbidden_tags is not None:
        w["tags"]["forbidden"] = sorted(set(w["tags"]["forbidden"]) | {t.lower() for t in o.forbidden_tags})
    if w["title"]["min_chars"] > w["title"]["max_chars"]:
        raise ValueError("title.min_chars が max_chars より大きい")
    w["tags"]["always_forbidden"] = list(ALWAYS_FORBIDDEN)
    return w
