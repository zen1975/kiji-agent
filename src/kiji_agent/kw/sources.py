"""候補 KW の取り込み口：キーワードプランナーから使う人が手で書き出した CSV。

画面の自動操作はしない（規約で使う人のアカウントが止まるおそれがあるため）。
"""

from __future__ import annotations

import csv
import io
import re

from kiji_agent.kw.models import Competition, Idea


def _competition(name: str) -> Competition:
    table: dict[str, Competition] = {
        "LOW": "LOW",
        "MEDIUM": "MEDIUM",
        "HIGH": "HIGH",
        "低": "LOW",
        "中": "MEDIUM",
        "高": "HIGH",
        "不明": "UNKNOWN",
    }
    return table.get(name.strip().upper(), table.get(name.strip(), "UNKNOWN"))


# ── CSV（キーワードプランナーの「キーワード候補をダウンロード」） ─────

_KEYWORD_COLS = ("Keyword", "キーワード")
_VOLUME_COLS = ("Avg. monthly searches", "月間平均検索ボリューム")
_COMP_COLS = ("Competition", "競合性")
_COMP_INDEX_COLS = ("Competition (indexed value)", "競合性（インデックス値）", "競合性 (インデックス値)")


def _decode(raw: bytes) -> str:
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    for enc in ("utf-8-sig", "cp932"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ValueError("CSV の文字コードを判別できない（UTF-16・UTF-8・Shift_JIS に対応）")


def _col(header: list[str], names: tuple[str, ...]) -> int | None:
    for i, h in enumerate(header):
        if h.strip() in names:
            return i
    return None


_NUM = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*([KkMm千万]?)")
_MULT = {"": 1, "k": 1_000, "m": 1_000_000, "千": 1_000, "万": 10_000}


def _numbers(cell: str) -> list[int]:
    """「590」「1,000」「1K – 10K」「1000～1万」などから数を取り出す。"""
    return [int(float(n.replace(",", "")) * _MULT[u.lower()]) for n, u in _NUM.findall(cell)]


def _int(cell: str) -> int | None:
    nums = _numbers(cell)
    return nums[0] if nums else None


def _volume(cell: str) -> tuple[int | None, str]:
    """(検索数, 幅表示ならその原文)。幅のときは下限を検索数にする。"""
    nums = _numbers(cell)
    if not nums:
        return None, ""
    return nums[0], (cell.strip() if len(nums) > 1 else "")


def parse_planner_csv(raw: bytes, seed: str = "") -> list[Idea]:
    """先頭の説明行を飛ばし、Keyword 列のある行を見出しとして読む。タブ区切り・カンマ区切りの両方。"""
    text = _decode(raw)
    lines = text.splitlines()
    start = next(
        (i for i, ln in enumerate(lines) if re.split(r"[\t,]", ln.strip(), maxsplit=1)[0] in _KEYWORD_COLS),
        None,
    )
    if start is None:
        raise ValueError("Keyword（キーワード）列の見出しが見つからない")
    body = "\n".join(lines[start:])
    delimiter = "\t" if "\t" in lines[start] else ","
    rows = list(csv.reader(io.StringIO(body), delimiter=delimiter))
    header = rows[0]
    k = _col(header, _KEYWORD_COLS)
    v, c, ci = _col(header, _VOLUME_COLS), _col(header, _COMP_COLS), _col(header, _COMP_INDEX_COLS)
    if k is None:
        raise ValueError("Keyword 列が無い")
    ideas: list[Idea] = []
    for r in rows[1:]:
        if len(r) <= k or not r[k].strip():
            continue
        volume, volume_range = _volume(r[v]) if v is not None and v < len(r) else (None, "")
        ideas.append(
            Idea(
                keyword=r[k].strip(),
                seed=seed,
                volume=volume,
                volume_range=volume_range,
                competition=_competition(r[c]) if c is not None and c < len(r) else "UNKNOWN",
                competition_index=_int(r[ci]) if ci is not None and ci < len(r) else None,
                source="csv",
            )
        )
    return ideas
