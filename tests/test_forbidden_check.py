"""禁止語検査そのもののテスト。語はすべて架空。"""

import importlib.util
from pathlib import Path
from types import ModuleType


def _load() -> ModuleType:
    path = Path(__file__).resolve().parents[1] / "scripts" / "forbidden_check.py"
    spec = importlib.util.spec_from_file_location("forbidden_check", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


fc = _load()


def test_ascii_word_matches_whole_word_only() -> None:
    m = fc.compile_words(["acme-paint", "how"])
    assert fc.scan_line("see acme-paint.example", m) == ["語「acme-paint」"]
    assert fc.scan_line("show the page", m) == []
    assert fc.scan_line("How to start", m) == ["語「how」"]


def test_japanese_word_matches_substring() -> None:
    m = fc.compile_words(["架空塗装"])
    assert fc.scan_line("株式会社架空塗装の記事", m) == ["語「架空塗装」"]


def test_email_and_phone_patterns() -> None:
    # 見本の文字列は実行時に組み立てる（このファイル自体が禁止語検査に当たらないように）
    bad_mail = "someone" + "@" + "acme.test"
    bad_tel = "03" + "-1234-5678"
    assert fc.scan_line("mail: info@example.com", []) == []
    assert fc.scan_line(f"mail: {bad_mail}", []) == [f"メール「{bad_mail}」"]
    assert fc.scan_line("tel 000-1234-5678", []) == []
    assert fc.scan_line(f"tel {bad_tel}", []) == [f"電話番号「{bad_tel}」"]
