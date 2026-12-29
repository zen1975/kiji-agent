"""HTML から本文・見出し・文・事実の手がかりを取り出す（判断はしない。数えて拾うだけ）。"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from bs4 import BeautifulSoup, Tag

_DROP_TAGS = ["script", "style", "nav", "header", "footer", "form", "noscript", "iframe"]
_MAIN_SELECTORS = ("main", "article", "#main", "#content", ".main", ".content", ".entry-content")


def soup_of(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "lxml")


_RELATED = re.compile(
    r"(^|[-_ ])(related|recommend|ranking|sidebar|widget|banner|ads?|popular|pickup|sns|share)([-_ ]|$)", re.I
)


_KEEP = {"html", "body", "main", "article"}
_MAX_SHARE = 0.4  # ページの文字の4割を超える塊は「関連記事の欄」ではない（外側の入れ物）ので落とさない


def _drop_related(soup: Any) -> None:
    total = len(soup.get_text(strip=True)) or 1
    for t in soup.find_all(True):
        if t.decomposed or t.name in _KEEP:
            continue
        names = [*(t.get("class") or []), str(t.get("id") or "")]
        if t.name != "aside" and not any(_RELATED.search(n) for n in names if n):
            continue
        if len(t.get_text(strip=True)) / total > _MAX_SHARE:
            continue
        t.decompose()


def main_content(html: str, drop_related: bool = False) -> tuple[str, str]:
    """(title, 本文 HTML) を返す。ヘッダー・フッター・ナビ・フォームは落とす。
    drop_related=True なら、サイドバー（aside）と、class/id が関連記事・広告・ランキングなどの塊も落とす
    （上位ページ用）。"""
    soup = soup_of(html)
    title = soup.title.get_text(strip=True) if soup.title else ""
    for t in soup(_DROP_TAGS):
        t.decompose()
    if drop_related:
        _drop_related(soup)
    for sel in _MAIN_SELECTORS:
        node = soup.select_one(sel)
        if node and len(node.get_text(strip=True)) > 300:
            return title, str(node)
    body = soup.body
    if body and len(body.get_text(strip=True)) > 0:
        return title, str(body)
    return title, str(soup)


def compact_text(text: str) -> str:
    """照合用：NFKC にして空白をすべて除く。"""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


def text_of(html: str) -> str:
    soup = soup_of(html)
    for t in soup(["script", "style"]):
        t.decompose()
    return soup.get_text("\n", strip=True)


def flatten_by_headings(html: str) -> str:
    """入れ子の深いテーマでも、文書順に「見出し → 本文」の平らな並びへ組み直す。

    h2 の「次の兄弟要素」を本文とみなす分割は、section/div で包むテーマだと何も取れない。
    """
    soup = soup_of(html)
    for t in soup(_DROP_TAGS):
        t.decompose()
    blocks: list[tuple[str, list[str]]] = [("(本文)", [])]
    for el in soup.find_all(["h1", "h2", "h3", "h4", "p", "li", "td", "th", "dd", "dt", "figcaption"]):
        text = el.get_text(" ", strip=True)
        if not text:
            continue
        if el.name in ("h1", "h2", "h3", "h4"):
            blocks.append((text, []))
        elif not (blocks[-1][1] and text in blocks[-1][1][-1]):
            blocks[-1][1].append(text)
    parts = []
    for heading, body in blocks:
        body_text = " ".join(dict.fromkeys(body)).strip()
        if body_text:
            parts.append(f"<h2>{heading}</h2><p>{body_text}</p>")
    return "".join(parts)


def sections(html: str) -> list[tuple[str, str]]:
    """h2 ごとの (見出し, 本文テキスト)。h2 が無ければ全体を1つにする。"""
    soup = soup_of(html)
    for t in soup(["script", "style"]):
        t.decompose()
    out: list[tuple[str, str]] = []
    h2s = soup.find_all("h2")
    for h2 in h2s:
        parts: list[str] = []
        sib = h2.find_next_sibling()
        while isinstance(sib, Tag) and sib.name != "h2":
            text = sib.get_text(" ", strip=True)
            if text:
                parts.append(text)
            sib = sib.find_next_sibling()
        if parts:
            out.append((h2.get_text(strip=True), "\n".join(parts)))
    if not h2s:
        text = soup.get_text("\n", strip=True)
        if text:
            out.append(("(本文)", text))
    return out


_SENT_SPLIT = re.compile(r"(?<=[。！？!?])|\n")


def split_sentences(text: str, min_len: int = 6) -> list[str]:
    return [s.strip() for s in _SENT_SPLIT.split(text) if len(s.strip()) >= min_len]


# ── 事実の手がかり（業種に依らない形だけ） ─────────────

_PREFS = (
    "北海道|青森県|岩手県|宮城県|秋田県|山形県|福島県|茨城県|栃木県|群馬県|埼玉県|千葉県|東京都|神奈川県|"
    "新潟県|富山県|石川県|福井県|山梨県|長野県|岐阜県|静岡県|愛知県|三重県|滋賀県|京都府|大阪府|兵庫県|"
    "奈良県|和歌山県|鳥取県|島根県|岡山県|広島県|山口県|徳島県|香川県|愛媛県|高知県|福岡県|佐賀県|"
    "長崎県|熊本県|大分県|宮崎県|鹿児島県|沖縄県"
)
_DASH = r"[-‐－ー]"
HINT_PATTERNS: dict[str, re.Pattern[str]] = {
    "postal": re.compile(rf"〒?\s*(\d{{3}}){_DASH}(\d{{4}})"),
    "tel": re.compile(rf"(0\d{{1,4}}{_DASH}\d{{1,4}}{_DASH}\d{{3,4}})"),
    "hours": re.compile(
        r"(?:営業時間|受付時間|診療時間)[：:\s]*"
        r"(\d{1,2}(?::\d{2}|時)\s*[〜~ー-]\s*\d{1,2}(?::\d{2}|時))"
    ),
    "closed": re.compile(r"(?:定休日|休業日|休診日)[：:\s]*([^。\n<]{1,30})"),
    "prefecture": re.compile(f"({_PREFS})"),
    "founded": re.compile(r"((?:創業|設立|開業)[：:\s]*\S{0,6}?\d{2,4}年)"),
    "license": re.compile(r"(?:許可|登録|免許)番?号?[：:\s]*([^\s。]{0,30}?第\s*\d+\s*号)"),
    "price": re.compile(r"(\d[\d,]*\s*(?:万円|円)(?:\s*[〜~～]\s*(?:\d[\d,]*\s*(?:万円|円))?)?)"),
    "years": re.compile(r"(\d+\s*年(?:以上|間|保証))"),
}


def regex_hints(text: str) -> dict[str, list[str]]:
    """文字列から、事実になりそうな値の候補を種類ごとに返す（重複は除く）。"""
    out: dict[str, list[str]] = {}
    for name, pat in HINT_PATTERNS.items():
        found: list[str] = []
        for m in pat.finditer(text):
            val = "-".join(m.groups()) if name == "postal" else re.sub(r"\s+", " ", m.group(1)).strip()
            if val not in found:
                found.append(val)
        if found:
            out[name] = found[:10]
    return out


def definition_pairs(html: str) -> dict[str, str]:
    """会社概要に多い dl/dt/dd と table の th/td の組を取り出す。"""
    soup = soup_of(html)
    out: dict[str, str] = {}
    for dl in soup.find_all("dl"):
        for dt, dd in zip(dl.find_all("dt"), dl.find_all("dd"), strict=False):
            k, v = dt.get_text(" ", strip=True), dd.get_text(" ", strip=True)
            if k and v:
                out[k] = v
    for tr in soup.find_all("tr"):
        th, td = tr.find("th"), tr.find("td")
        if th and td:
            k, v = th.get_text(" ", strip=True), td.get_text(" ", strip=True)
            if k and v:
                out[k] = v
    return out
