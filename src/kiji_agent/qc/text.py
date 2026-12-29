"""QC で使う、本文の取り出しと数え上げ（判断はしない）。"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from bs4 import BeautifulSoup

_SENT_END = re.compile(r"(です|ます|ました|ません|でした|ましょう|ください)$")


def soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "lxml")


_BLOCKS = ("p", "h2", "h3", "h4", "li", "td", "th", "tr", "blockquote", "figcaption", "div", "br", "table")


def plain(html: str) -> str:
    """タグを除いた本文。改行はブロック要素の切れ目にだけ入れる（strong や a では切らない）。"""
    s = soup(html)
    for t in s.find_all(_BLOCKS):
        t.append("\n")
    lines = (ln.strip() for ln in s.get_text("").splitlines())
    return "\n".join(ln for ln in lines if ln)


def prose_text(html: str) -> str:
    """文章の判定に使う本文：見出し・表・図の説明は文ではないので除く。"""
    s = soup(html)
    for t in s.find_all(["h1", "h2", "h3", "h4", "table", "figcaption"]):
        t.decompose()
    return plain(str(s))


def compact(text: str) -> str:
    """文字数を数える形：空白を除く。"""
    return re.sub(r"\s", "", text)


_END = re.compile(r"(です|ます|ました|ません|でした|ましょう|ください)$")


def listy_paragraphs(html: str) -> list[str]:
    """語を並べただけの段落の頭。並べた形（短い読点区切りが8つ以上・空白区切りが6つ以上）で、
    しかも です/ます で終わる文が半分未満のものだけ。文の中の列挙（「〜まで承っております。」）は通す。"""
    s = soup(html)
    for t in s.find_all(["h1", "h2", "h3", "h4", "table", "figcaption"]):
        t.decompose()
    out = []
    for p in s.find_all(["p", "li", "blockquote"]):
        raw = p.get_text("")
        c = compact(raw)
        if len(c) < 30:
            continue
        clauses = [x for x in re.split(r"[、。！？!?]", c) if x]
        avg = sum(map(len, clauses)) / len(clauses)
        gaps = len(re.findall(r"\S\s+\S", raw.strip()))
        listy = (len(clauses) >= 8 and avg < 7) or gaps >= 6
        sents = [x for x in re.split(r"[。！？!?]", c) if x]
        desu = sum(1 for x in sents if _END.search(x)) / len(sents)
        if listy and desu < 0.5:
            out.append(c[:40])
    return out


def prose_measure(text: str) -> tuple[float, float, int]:
    """(です/ます終止率, 読点で区切った平均の長さ, 文の数)。語の羅列はどちらも低く出る。"""
    # 段落の切れ目も文の切れ目として扱う（句点の無い語の羅列が前の文に混ざらないように）
    sents = [compact(s) for s in re.split(r"[。！？!?\n]", text) if compact(s)]
    if not sents:
        return 0.0, 0.0, 0
    desu = sum(1 for s in sents if _SENT_END.search(s)) / len(sents)
    clauses = [c for s in sents for c in s.split("、") if c]
    avg = sum(len(c) for c in clauses) / len(clauses) if clauses else 0.0
    return round(desu, 3), round(avg, 1), len(sents)


# ── 数字の照合 ──────────────────────────────

_RANGE = r"\s*[~〜～\-‐－–—−]\s*"


def _nfkc(text: str) -> str:
    t = unicodedata.normalize("NFKC", text)
    return re.sub(r"(?<=\d),(?=\d{3})", "", t)  # 1,200 → 1200


_TEL = re.compile(r"(?<!\d)(0\d{1,4})[-‐－ー](\d{1,4})[-‐－ー](\d{3,4})(?!\d)")
_POSTAL = re.compile(r"〒\s*(\d{3})[-‐－ー](\d{4})")
_MONEY = re.compile(rf"(\d+(?:\.\d+)?)(万円|円|万)?(?:{_RANGE}(\d+(?:\.\d+)?)(万円|円))?")
_YEAR = re.compile(r"(?<!\d)((?:19|20)\d{2})年(?!目|間|以上|以内|後|前|保証|分)")
_COUNT = re.compile(r"(?<![\d.])(\d+)(件|名|人)")
_WARRANTY = re.compile(r"(?<![\d.])(\d+)\s*年(?:間)?[^\d。、]{0,6}保証|保証[^。\d]{0,10}?(\d+)\s*年")
_ANY_UNIT = re.compile(
    r"(?<![\d.])(\d+(?:\.\d+)?)\s*(%|割|倍|年|か月|ヶ月|カ月|日|週間|時間|分|回|人|社|台|㎡|平米|坪|cm|mm|kg)"
)


def _money(text: str) -> set[str]:
    out: set[str] = set()
    for m in _MONEY.finditer(text):
        a, ua, b, ub = m.groups()
        if b is None:
            if ua in ("万円", "円"):
                out.add(f"{a}{ua}")
            continue
        out.add(f"{b}{ub}")
        out.add(f"{a}{ua if ua in ('万円', '円') else ('万円' if ua == '万' else ub)}")
    return out


def checkable_numbers(text: str) -> dict[str, set[str]]:
    """照合できる種類の数字（電話・郵便番号・金額・西暦年・件数/人数・保証の年数）を、正規化した形で返す。"""
    t = _nfkc(text)
    tel = {"".join(m.groups()) for m in _TEL.finditer(t)}
    t2 = _TEL.sub(" ", t)
    postal = {"".join(m.groups()) for m in _POSTAL.finditer(t2)}
    t3 = _POSTAL.sub(" ", t2)
    return {
        "電話": tel,
        "郵便番号": postal,
        "金額": _money(t3),
        "西暦年": {m.group(1) + "年" for m in _YEAR.finditer(t3)},
        # 「3人家族」のような一般の話は数えず、100人以上（利用者数などの実績）だけを照合する
        "件数・人数": {
            m.group(1) + m.group(2)
            for m in _COUNT.finditer(t3)
            if m.group(2) != "人" or int(m.group(1)) >= 100
        },
        "保証の年数": {(m.group(1) or m.group(2)) + "年" for m in _WARRANTY.finditer(t3)},
    }


def unit_numbers(text: str) -> set[str]:
    """単位つきの数字すべて（照合しない種類も含む。参考の一覧に使う）。"""
    return {m.group(1) + m.group(2) for m in _ANY_UNIT.finditer(_nfkc(text))}


def norm_value(v: str) -> str:
    """事実の値と本文の比較用（NFKC・桁区切りなし・範囲記号をそろえる・空白なし）。"""
    t = _nfkc(v)
    t = re.sub(rf"(?<=\d){_RANGE}(?=\d)", "〜", t)
    t = re.sub(rf"(?<=[円日月年分間名件%]){_RANGE}(?=\d)", "〜", t)
    return compact(t)


def shingles(text: str, n: int) -> set[str]:
    t = compact(unicodedata.normalize("NFKC", text))
    return {t[i : i + n] for i in range(max(0, len(t) - n + 1))}


# ── 構造・文字の検査の下回り ─────────────────────

_CHECK_TAGS = (
    "p",
    "h2",
    "h3",
    "h4",
    "strong",
    "b",
    "em",
    "a",
    "table",
    "tr",
    "td",
    "th",
    "figure",
    "blockquote",
)


def unbalanced_tags(html: str) -> list[str]:
    """生の HTML で、開始タグと終了タグの数が合わないタグ（パーサーが補う前の文字列で数える）。"""
    bad = []
    for t in _CHECK_TAGS:
        opened = len(re.findall(rf"<{t}(?:\s[^>]*)?>", html, re.I))
        closed = len(re.findall(rf"</{t}\s*>", html, re.I))
        if opened != closed:
            bad.append(f"{t}（開始 {opened}・終了 {closed}）")
    return bad


_FOREIGN = re.compile(r"[\uAC00-\uD7AF\u1100-\u11FF\u0400-\u04FF\u0E00-\u0E7F\u0600-\u06FF\u0590-\u05FF]+")


def foreign_scripts(text: str) -> list[str]:
    """ハングル・キリル・タイ・アラビア・ヘブライ文字（生成の崩れで混ざることがある）。"""
    return sorted(set(_FOREIGN.findall(text)))


def _ordered(html: str) -> list[Any]:
    return list(soup(html).find_all(["h2", "h3", "h4", "p", "a", "table", "figure", "blockquote", "div"]))


def last_section_links(html: str) -> set[str]:
    """最後の H2 より後ろにあるリンク。"""
    els = _ordered(html)
    idx = max((i for i, e in enumerate(els) if e.name == "h2"), default=-1)
    out = set()
    for e in els[idx + 1 :]:
        if e.name == "a" and isinstance(e.get("href"), str):
            out.add(e.get("href"))
    return out


def h2_section(html: str, heading: str) -> str | None:
    """指定した H2 の見出しから次の H2 までの本文（見出しは空白を除いて比べる）。無ければ None。"""
    want = compact(_nfkc(heading))
    out: list[str] = []
    inside = False
    for e in soup(html).find_all(["h2", "h3", "h4", "p", "li", "td", "th", "blockquote", "figcaption"]):
        if e.name == "h2":
            if inside:
                break
            inside = compact(_nfkc(e.get_text())) == want
            continue
        if inside:
            out.append(e.get_text())
    return "\n".join(out) if inside or out else None


def blocks(html: str) -> list[str]:
    """段落・表のセル・リストの項目などの文字（見出しを除く）。"""
    return [e.get_text() for e in soup(html).find_all(["p", "li", "td", "th", "blockquote", "figcaption"])]


def lead_text(html: str) -> str:
    """最初の H2 より前の本文（導入文）。"""
    out = []
    for e in soup(html).find_all(["h2", "p"]):
        if e.name == "h2":
            break
        out.append(e.get_text())
    return "\n".join(out)


def has_value(text: str, value: str) -> bool:
    """値が本文にあるか。数字は前後が別の数字に続かないこと（「7日」は「17日」に当たらない）。"""
    t, v = norm_value(text), norm_value(value)
    if not v:
        return False
    pre = r"(?<!\d)" if v[0].isdigit() else ""
    post = r"(?![\d.])" if v[-1].isdigit() else ""
    return re.search(pre + re.escape(v) + post, t) is not None


_SCOPE_NUM = re.compile(r"\d[\d,]*(?:\.\d+)?(?:年|か月|ヶ月|カ月|月|週|日|件|棟|戸|名|人|社|%)")


def scope_numbers(text: str) -> list[str]:
    """集計の範囲に出てくる期間・件数の数字（例：2025年・1月・12月・42件）。"""
    return list(dict.fromkeys(m.group(0) for m in _SCOPE_NUM.finditer(_nfkc(text))))


_CJK_RUN = re.compile(r"[\u4e00-\u9fff\u30a0-\u30ffー々]{2,}")


def cjk_bigrams(text: str) -> set[str]:
    """漢字・カタカナの2字組（言い換えても残りやすい中身の語の断片）。"""
    t = _nfkc(text)
    return {m[i : i + 2] for m in _CJK_RUN.findall(t) for i in range(len(m) - 1)}


_QUOTE = re.compile(r"「([^「」]{1,400})」")


def quotes(text: str, min_chars: int) -> list[str]:
    """min_chars 字以上の「」の中の言葉。"""
    return [m.group(1) for m in _QUOTE.finditer(text) if len(compact(m.group(1))) >= min_chars]


def faq_blocks(html: str, heading_pattern: str) -> list[tuple[str, str]] | None:
    """FAQ の H2 の下の (質問, 回答)。FAQ の H2 が無ければ None。回答は質問の直後の段落。"""
    pat = re.compile(heading_pattern, re.I)
    els = [e for e in soup(html).find_all(["h2", "h3", "h4", "p"])]
    start = next((i for i, e in enumerate(els) if e.name == "h2" and pat.search(e.get_text())), None)
    if start is None:
        return None
    out: list[tuple[str, str]] = []
    for e in els[start + 1 :]:
        if e.name == "h2":
            break
        if e.name == "h3":
            out.append((e.get_text(" ", strip=True), ""))
        elif e.name == "p" and out and not out[-1][1]:
            out[-1] = (out[-1][0], e.get_text(" ", strip=True))
    return out


_DOUBLE_PARTICLE = re.compile(r"(?<![ぁ-ん])(をを|がが|はは|にに|でで|へへ|とと)(?![ぁ-ん])")
_REPEAT = re.compile(r"([\u4E00-\u9FFF\u30A0-\u30FF]{2,})\1")
_JUNK = re.compile(r"(\*\*|^#{1,4}\s|\[[^\]]+\]\(|〇〇|ＸＸ|XX|TODO|ここに.{0,6}を入れ)", re.M)
_SENT = re.compile(r"[^。！？\n]+[。！？]?")
_PAIRS = (("「", "」"), ("（", "）"), ("『", "』"), ("【", "】"))


def sentences(text: str) -> list[str]:
    out = []
    for m in _SENT.finditer(text):
        t = compact(m.group(0))
        if t:
            out.append(t)
    return out


_PARTICLE_START = re.compile(r"^(は|が|を|に|で|と|も|の|へ|や)[^\u3040-\u309F]")
_PARA_END = re.compile(r"[。！？!?」）)]$")
_REDUNDANT = (
    "まず最初に",
    "一番最初",
    "後で後悔",
    "必ず必要",
    "あらかじめ予約",
    "過半数を超え",
    "各家庭ごと",
)


def _not_cp932(text: str) -> list[str]:
    bad = []
    for ch in set(text):
        try:
            ch.encode("cp932")
        except UnicodeEncodeError:
            if not ch.isspace():
                bad.append(ch)
    return sorted(bad)


def paragraph_defects(html: str) -> list[str]:
    """段落の形の崩れの候補（助詞で始まる・文で終わらない）。"""
    out = []
    for p in soup(html).find_all("p"):
        t = p.get_text(strip=True)
        if not t:
            continue
        if _PARTICLE_START.match(t):
            out.append(f"助詞で始まる段落: {t[:20]}…")
        if len(t) >= 20 and not _PARA_END.search(t):
            out.append(f"文で終わらない段落: …{t[-20:]}")
    return out


def prose_defects(text: str) -> list[str]:
    """文章の崩れの候補（合否には使わない）。"""
    out: list[str] = []
    out += [f"重言: {r}" for r in _REDUNDANT if r in text]
    out += [f"日本で一般に使わない文字（簡体字など）: {c}" for c in _not_cp932(text)]
    out += [f"助詞の重なり: {m.group(0)}" for m in _DOUBLE_PARTICLE.finditer(text)]
    out += [f"語の繰り返し: {m.group(0)}" for m in _REPEAT.finditer(text)]
    out += [f"書式の残り: {m.group(0)}" for m in _JUNK.finditer(text)]
    sents = [m.group(0).strip() for m in _SENT.finditer(text) if m.group(0).strip()]
    out += [f"長い文（{len(x)} 字）: {x[:30]}…" for x in sents if len(x) > 160]
    ends = [x.rstrip("。！？")[-2:] for x in sents if len(x) >= 10]
    for i in range(len(ends) - 4):
        if len(set(ends[i : i + 5])) == 1:
            out.append(f"同じ文末が5回続く: 「{ends[i]}」 {sents[i][:20]}…")
            break
    for o, c in _PAIRS:
        if text.count(o) != text.count(c):
            out.append(f"括弧の数が合わない: {o}{text.count(o)}・{c}{text.count(c)}")
    seen: dict[str, int] = {}
    for x in sents:
        if len(x) >= 30:
            seen[x] = seen.get(x, 0) + 1
    out += [f"同じ文が {n} 回: {x[:30]}…" for x, n in seen.items() if n > 1]
    return out
