"""テスト全体の設定。"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _fixed_today(monkeypatch: pytest.MonkeyPatch) -> None:
    # デモの企業 DB の確認日（2026-12-29）から見た日付に固定する（年がたっても結果が変わらないように）
    monkeypatch.setenv("KIJI_TODAY", "2026-12-30")
