"""作業場所（workspace）と企業 key の扱い。

企業 key はディレクトリ名になり、MCP の入力にもなるので、使える文字を固定する。
"""

from __future__ import annotations

import os
import re
from datetime import date
from pathlib import Path

KEY_PATTERN = r"^[a-z0-9][a-z0-9-]{0,63}$"
_KEY_RE = re.compile(KEY_PATTERN)


class InvalidKeyError(ValueError):
    """企業 key が決まった形でない。"""


def validate_key(key: str) -> str:
    if not _KEY_RE.fullmatch(key):
        raise InvalidKeyError(f"企業 key は英小文字・数字・ハイフンで64字まで: {key!r}")
    return key


def workspace_root() -> Path:
    """環境変数 KIJI_WORKSPACE があればそこ、無ければ今いる場所の workspace/。"""
    return Path(os.environ.get("KIJI_WORKSPACE", "workspace")).resolve()


def company_dir(key: str, root: Path | None = None) -> Path:
    return (root or workspace_root()) / "companies" / validate_key(key)


def today() -> date:
    """今日の日付。KIJI_TODAY（YYYY-MM-DD）があればその日（デモ・テストで結果を固定するため）。"""
    v = os.environ.get("KIJI_TODAY", "").strip()
    if v:
        try:
            return date.fromisoformat(v)
        except ValueError as e:
            raise ValueError(f"KIJI_TODAY の形が違う（YYYY-MM-DD）: {v!r}") from e
    return date.today()


def repo_root() -> Path:
    """同梱物（examples/・config/）を探すための、パッケージから見たリポジトリの場所。"""
    return Path(__file__).resolve().parents[2]
