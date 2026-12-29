"""QC の各項目。どれも (項目名, 状態, 詳細, 根拠) を返し、合否は数えた結果だけで決める。

状態は次の4つ。
- OK / NG：判定した結果
- 参考：合否には使わない情報（直すかはエージェントが判断する）
- 未実施：判定に必要なもの（ネットワークなど）が無く、判定していない。合格とは扱わない
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import urlparse

from kiji_agent.article.models import Article, Plan
from kiji_agent.db.models import EXPERIENCE_KINDS, Company, OriginalItem, Originals, Rules
from kiji_agent.design import relation as relation_mod
from kiji_agent.design import stats, vocab
from kiji_agent.design.service import Design, exclude_words
from kiji_agent.design.vocab import normalize
from kiji_agent.kw import filter as kwfilter
from kiji_agent.paths import today as paths_today
from kiji_agent.qc import text as qtext

Status = Literal["OK", "NG", "参考", "未実施"]


@dataclass
class Item:
    name: str
    status: Status
    detail: str
    evidence: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "status": self.status,
            "detail": self.detail,
            "evidence": self.evidence[:30],
        }


@dataclass
class Inputs:
    article: Article
    company: Company
    rules: Rules
    design: Design
    writing: dict[str, Any]
    known_urls: set[str]  # 読み取り済みの自社ページ・既存記事の URL
    others: list[tuple[str, str]]  # (名前, 本文) 比べる相手：自社の既存記事・workspace 内の他の記事
    kw_used: bool = False
    link_status: dict[str, int] | None = None  # URL → HTTP 状態（--live-links のときだけ）
    plan: Plan | None = None
    top_texts: list[tuple[str, str]] = field(default_factory=list)  # (URL, 本文) 保存した上位ページ
    parent_text: str | None = None  # 子記事のとき、親記事の本文（読めたときだけ）
    siblings: list[relation_mod.Parent] = field(default_factory=list)  # 同じ会社の他の記事
    sibling_texts: list[tuple[str, str]] = field(default_factory=list)  # (名前, 本文) 同じ会社の他の記事
    other_company_names: list[str] = field(default_factory=list)  # workspace の他の企業の名前
    titles_elsewhere: list[tuple[str, str]] = field(default_factory=list)  # (名前, タイトル) workspace 全体
    stop: frozenset[str] = frozenset()
    originals: Originals | None = None  # originals.yaml（読めたときだけ）
    originals_error: str = ""  # originals.yaml が使えない理由


def _ok(cond: bool) -> Status:
    return "OK" if cond else "NG"


# ── 日本語の文章か ─────────────────────────────


def prose(x: Inputs, body: str) -> list[Item]:
    desu, clause, n = qtext.prose_measure(qtext.prose_text(x.article.html))
    listy = qtext.listy_paragraphs(x.article.html)
    p = x.writing["prose"]
    return [
        Item(
            "です/ます率",
            _ok(desu >= p["min_desu_masu_ratio"]),
            f"{desu:.2f}（下限 {p['min_desu_masu_ratio']}・文 {n}）",
        ),
        Item(
            "読点の間隔",
            _ok(clause >= p["min_clause_chars"]),
            f"平均 {clause:.1f} 字（下限 {p['min_clause_chars']}）",
        ),
        Item(
            "語の羅列の段落",
            _ok(not listy),
            "なし" if not listy else f"{len(listy)} 段落。文として書き直す（語を並べて足さない）",
            listy,
        ),
    ]


# ── 形式 ──────────────────────────────────


def form(x: Inputs, body: str) -> list[Item]:
    a, w = x.article, x.writing
    s = qtext.soup(a.html)
    items = []
    tl = len(a.title)
    items.append(
        Item(
            "タイトルの字数",
            _ok(w["title"]["min_chars"] <= tl <= w["title"]["max_chars"]),
            f"{tl} 字（{w['title']['min_chars']}〜{w['title']['max_chars']}）",
        )
    )
    if w["keyword"]["in_title"]:
        miss = [k for k in a.keyword.split() if normalize(k) not in normalize(a.title)]
        items.append(
            Item(
                "タイトルの KW",
                _ok(not miss),
                "KW の語がすべて入っている" if not miss else "入っていない語: " + "・".join(miss),
                miss,
            )
        )
    ml = len(a.meta_description)
    m = w["meta_description"]
    items.append(
        Item(
            "メタ説明の字数",
            _ok(m["min_chars"] <= ml <= m["max_chars"]),
            f"{ml} 字（{m['min_chars']}〜{m['max_chars']}）",
        )
    )
    chars = len(qtext.compact(body))
    items.append(
        Item(
            "本文の字数",
            _ok(chars >= w["body"]["min_chars"]),
            f"{chars:,} 字（下限 {w['body']['min_chars']:,}）",
        )
    )
    n2 = len(s.find_all("h2"))
    h = w["headings"]
    items.append(
        Item("H2 の数", _ok(h["h2_min"] <= n2 <= h["h2_max"]), f"{n2} 個（{h['h2_min']}〜{h['h2_max']}）")
    )
    allowed = set(w["tags"]["allowed"]) - set(w["tags"]["forbidden"]) - set(w["tags"]["always_forbidden"])
    bad = sorted({t.name for t in s.find_all(True) if t.name not in allowed | {"html", "body"}})
    items.append(Item("使えないタグ", _ok(not bad), "なし" if not bad else "あり: " + ", ".join(bad), bad))
    attrs = sorted({k for t in s.find_all(True) for k in t.attrs if k.startswith("on") or k == "style"})
    items.append(
        Item("危ない属性", _ok(not attrs), "なし" if not attrs else "あり: " + ", ".join(attrs), attrs)
    )
    unclosed = qtext.unbalanced_tags(a.html)
    items.append(
        Item(
            "タグの閉じ忘れ",
            _ok(not unclosed),
            "なし" if not unclosed else "開始と終了の数が合わない: " + ", ".join(unclosed),
            unclosed,
        )
    )
    empty = sorted({t.name for t in s.find_all(["h2", "h3", "h4", "p"]) if not t.get_text(strip=True)})
    items.append(
        Item("空の見出し・段落", _ok(not empty), "なし" if not empty else "あり: " + ", ".join(empty))
    )
    foreign = qtext.foreign_scripts(body + a.title + a.meta_description)
    items.append(
        Item(
            "日本語以外の文字",
            _ok(not foreign),
            "なし" if not foreign else "混入: " + "・".join(foreign[:10]),
            foreign,
        )
    )
    paras = [qtext.compact(p.get_text()) for p in s.find_all("p")]
    long = [p for p in paras if len(p) >= 40]
    dup = sorted({p[:40] for p in long if sum(1 for q in long if q[:40] == p[:40]) > 1})
    items.append(Item("記事内の重複段落", _ok(not dup), "なし" if not dup else f"{len(dup)} 種", dup))
    return items


# ── 事実 ──────────────────────────────────


def facts(x: Inputs, body: str) -> list[Item]:
    a, c = x.article, x.company
    by_id = {f.id: f for f in c.facts}
    unknown = [f for f in a.facts_used if f not in by_id]
    nbody = qtext.norm_value(body)
    missing = []
    for fid in a.facts_used:
        f = by_id.get(fid)
        if f:
            missing += [f"{fid}: {v}" for v in f.values if qtext.norm_value(v) not in nbody]
    items = [
        Item(
            "使った事実の id",
            _ok(not unknown),
            "すべて company.yaml にある" if not unknown else "無い id: " + ", ".join(unknown),
            unknown,
        ),
        Item(
            "使った事実の値",
            _ok(not missing),
            "本文に出ている"
            if not missing
            else f"{len(missing)} 件が本文に無い（facts_used から外すか本文に書く）",
            missing,
        ),
    ]
    own = [o.text() for o in _approved(x).values() if o.id in set(a.originals_used)]
    corpus_text = "\n".join(
        [*(f.statement for f in c.facts), *own, *(p.profile for p in c.people), *(cl.text for cl in a.claims)]
    )
    have = qtext.checkable_numbers(corpus_text)
    found = qtext.checkable_numbers(body)
    unsourced = [f"{kind}: {v}" for kind, vals in found.items() for v in sorted(vals) if v not in have[kind]]
    absent = [cl.text for cl in a.claims if qtext.norm_value(cl.text) not in nbody]
    items.append(
        Item(
            "出典の記述が本文にあるか",
            _ok(not absent),
            "claims の text はすべて本文にある" if not absent else "本文に無い claims がある",
            absent,
        )
    )
    if a.claims and x.writing["citations"]["name_in_body"]:
        blocks = [qtext.norm_value(b) for b in qtext.blocks(a.html)]
        unnamed = []
        for cl in a.claims:
            name = qtext.norm_value(cl.source_name)
            near = [b for b in blocks if qtext.norm_value(cl.text) in b]
            if not name or not any(name in b for b in near):
                unnamed.append(f"{cl.text} ← {cl.source_name or '（source_name が無い）'}")
        items.append(
            Item(
                "出典の明示",
                _ok(not unnamed),
                "DB の外の数字は、同じ段落に出典の名前がある"
                if not unnamed
                else f"{len(unnamed)} 件。数字と同じ段落に出典の名前（claims の source_name）を書く",
                unnamed,
            )
        )
    if a.claims:
        items.append(
            Item(
                "出典を使った記述",
                "参考",
                f"{len(a.claims)} 件。DB の外の数字。使う人に出典を確かめてもらう",
                [f"{cl.text} ← {cl.source}" for cl in a.claims],
            )
        )
    other = sorted(qtext.unit_numbers(body) - qtext.unit_numbers(corpus_text))
    if other:
        items.append(
            Item(
                "照合していない数字",
                "参考",
                f"{len(other)} 種。DB の事実と食い違っていないか、自分で見比べる",
                other,
            )
        )
    items.append(
        Item(
            "出典の無い数字",
            _ok(not unsourced),
            "無い（電話・郵便番号・金額・西暦年・件数/人数・保証の年数を照合）"
            if not unsourced
            else f"{len(unsourced)} 件。company.yaml の事実・使った独自のネタ・article.json の claims"
            "（出典 URL つき）のどれにも無い",
            unsourced,
        )
    )
    return items


# ── 禁止事項 ────────────────────────────────


def prohibitions(x: Inputs, body: str, cfg: kwfilter.FilterConfig) -> list[Item]:
    r, c = x.rules, x.company
    nb = normalize(body + x.article.title + x.article.meta_description)
    ng_terms = [t.term for t in r.ng_terms if normalize(t.term) in nb]
    topics = [t.split("（")[0] for t in r.ng_topics]
    ng_topics = [t for t in topics if t and normalize(t) in nb]
    brands = [b for b in r.other_brands if normalize(b) in nb]
    own = normalize(" ".join([c.name, *c.services, *(f.statement for f in c.facts)]))
    known = sorted(
        {
            n
            for names in cfg.known_names.values()
            for n in names
            if normalize(n) in nb and normalize(n) not in own
        }
    )
    items = [
        Item(
            "使わない表現",
            _ok(not ng_terms),
            "なし" if not ng_terms else "あり: " + "・".join(ng_terms),
            ng_terms,
        ),
        Item(
            "扱わない話題",
            _ok(not ng_topics),
            "なし" if not ng_topics else "あり: " + "・".join(ng_topics),
            ng_topics,
        ),
        Item(
            "他社名",
            _ok(not brands),
            "なし（rules.yaml の other_brands）" if not brands else "あり: " + "・".join(brands),
            brands,
        ),
    ]
    if known:
        # 同じ綴りの別の語もあるので、よく知られた名前は疑いとして示すだけ（判断はエージェント）
        items.append(
            Item("他社名の疑い", "参考", "・".join(known) + "。他社名なら消し、別の語なら残す", known)
        )
    if r.regulations:
        items.append(
            Item(
                "業種の規制",
                "参考",
                "スクリプトでは判定しない。読み直して確かめる: " + " / ".join(r.regulations),
            )
        )
    places = sorted({m for m in kwfilter.PLACES.findall(body) if m not in "".join(c.areas)})
    if places:
        items.append(Item("対応地域の外の地名", "参考", "・".join(places[:10]), places))
    return items


# ── 共起語の種類 ─────────────────────────────


def variety(x: Inputs, body: str) -> list[Item]:
    v = x.writing["variety"]
    rows = x.design.vocabulary
    nb = normalize(body)
    chars = len(qtext.compact(body))
    if len(rows) < v["min_vocabulary"]:
        return [
            Item(
                "共起語の種類",
                "NG",
                f"設計の候補が {len(rows)} 語しかない（{v['min_vocabulary']} 語以上）。設計を作り直す",
            )
        ]
    used = [r.word for r in rows if r.word.lower() in nb]
    floor = int(min(v["per_1000"] * chars / 1000, v["share"] * len(rows)))
    miss = [r.word for r in rows if r.word.lower() not in nb]
    detail = f"{len(used)} 種（下限 {floor}・本文 {chars:,} 字・候補 {len(rows)} 語）"
    if len(used) < floor:
        detail += "。足りない語は、語を差し込まず、話題として書き足す"
    return [Item("共起語の種類", _ok(len(used) >= floor), detail, miss[:30])]


# ── 重複 ──────────────────────────────────


def similarity(x: Inputs, body: str) -> list[Item]:
    s = x.writing["similarity"]
    mine = qtext.shingles(body, s["shingle_chars"])
    worst = ("", 0.0)
    for name, other in x.others:
        if not mine:
            break
        r = len(mine & qtext.shingles(other, s["shingle_chars"])) / len(mine)
        if r > worst[1]:
            worst = (name, r)
    st: Status = "NG" if worst[1] >= s["ng"] else ("参考" if worst[1] >= s["warn"] else "OK")
    items = [
        Item(
            "他の記事との重なり",
            st,
            f"最大 {worst[1]:.1%}（{worst[0] or '比べる記事なし'}・不合格 {s['ng']:.0%} 以上）",
            [worst[0]] if worst[0] else [],
        ),
        Item("KW の重複", _ok(not x.kw_used), "なし" if not x.kw_used else "他社または過去の履歴で使用済み"),
    ]
    return items


# ── リンク ─────────────────────────────────


def links(x: Inputs) -> list[Item]:
    a, c, r = x.article, x.company, x.rules
    hrefs: list[str] = []
    for t in qtext.soup(a.html).find_all("a"):
        h = t.get("href")
        hrefs.append(h if isinstance(h, str) else "")
    own_host = urlparse(c.site_url).netloc if c.site_url else ""
    cited = {cl.source for cl in a.claims}
    cta = r.cta.url if r.cta else ""
    bad_scheme = [h for h in hrefs if not h.startswith(("https://", "http://"))]
    external = [
        h
        for h in hrefs
        if h.startswith("http") and urlparse(h).netloc != own_host and h not in cited and h != cta
    ]
    known = {u.rstrip("/") for u in x.known_urls}
    unknown_own = [
        h
        for h in hrefs
        if h.startswith("http") and urlparse(h).netloc == own_host and h.rstrip("/") not in known and h != cta
    ]
    items = [
        Item(
            "リンクの形",
            _ok(not bad_scheme),
            "すべて http(s) の絶対 URL" if not bad_scheme else "相対・その他: " + ", ".join(bad_scheme[:5]),
            bad_scheme,
        ),
        Item(
            "外部へのリンク",
            _ok(not external),
            "なし（出典と CTA を除く）" if not external else f"{len(external)} 件",
            external,
        ),
        Item(
            "自社 URL の実在",
            _ok(not unknown_own),
            "読み取り済みのページだけ" if not unknown_own else "読み取り済みでない自社 URL",
            unknown_own,
        ),
    ]
    if r.cta:
        has = any(h == cta for h in hrefs)
        items.append(
            Item("CTA", _ok(has), "rules.yaml の CTA の飛び先がある" if has else f"CTA の飛び先が無い: {cta}")
        )
        if has and x.writing["cta"]["at_end"]:
            at_end = cta in qtext.last_section_links(a.html)
            items.append(
                Item(
                    "CTA の位置",
                    _ok(at_end),
                    "最後の見出し（H2）の中にある" if at_end else "最後の H2 の中に CTA のリンクを置く",
                )
            )
    if x.design.internal_links:
        n_int = len(
            {
                h.rstrip("/")
                for h in hrefs
                if h.startswith("http") and urlparse(h).netloc == own_host and h != cta
            }
        )
        need = x.writing["links"]["internal_min"]
        items.append(
            Item("内部リンクの数", _ok(n_int >= need), f"自社ページへのリンク {n_int} 件（{need} 件以上）")
        )
    if x.link_status is None:
        items.append(
            Item("リンクの到達", "未実施", "ネットワークを使う確認は --live-links のときだけ。未確認のまま")
        )
    else:
        dead = [f"{u} → {code}" for u, code in x.link_status.items() if code not in (200, -1)]
        blocked = [u for u, code in x.link_status.items() if code == -1]
        if dead:
            items.append(Item("リンクの到達", "NG", f"{len(dead)} 件が 200 以外", dead))
        elif blocked:
            items.append(Item("リンクの到達", "未実施", "robots.txt で確かめられないリンクがある", blocked))
        else:
            items.append(Item("リンクの到達", "OK", "すべて 200"))
    return items


# ── 構造 ──────────────────────────────────


def plan_match(x: Inputs) -> list[Item]:
    """設計（plan.yaml）と記事の見出しが合っているか。H2 は合否、H3 は参考。"""
    if x.plan is None:
        return []
    s = qtext.soup(x.article.html)
    faq = re.compile(x.writing["faq"]["heading_pattern"], re.I)
    h2 = [qtext.compact(e.get_text()) for e in s.find_all("h2")]
    h2_body = [h for h in h2 if not faq.search(h)]
    want = [qtext.compact(sec.h2) for sec in x.plan.sections if not faq.search(sec.h2)]
    missing = [w for w in want if w not in h2_body]
    extra = [h for h in h2_body if h not in want]
    order_ok = [h for h in h2_body if h in want] == [w for w in want if w in h2_body]
    problems = []
    if missing:
        problems.append("plan に有って記事に無い H2: " + "、".join(missing))
    if extra:
        problems.append("plan に無い H2: " + "、".join(extra))
    if not order_ok:
        problems.append("H2 の順番が plan と違う")
    items = [
        Item(
            "設計との一致（H2）",
            _ok(not problems),
            "H2 は plan.yaml のとおり"
            if not problems
            else "。".join(problems) + "。plan.yaml を直して design check をやり直すか、記事を直す",
            [*missing, *extra],
        )
    ]
    h3 = {qtext.compact(e.get_text()) for e in s.find_all("h3")}
    lost3 = [h for sec in x.plan.sections for h in sec.h3 if qtext.compact(h) not in h3]
    if lost3:
        items.append(
            Item("設計との一致（H3）", "参考", f"plan にあって記事に無い H3 が {len(lost3)} 個", lost3)
        )
    return items


def structure(x: Inputs, body: str) -> list[Item]:
    w, html = x.writing, x.article.html
    s = qtext.soup(html)
    n2, n3 = len(s.find_all("h2")), len(s.find_all("h3"))
    ratio = n3 / n2 if n2 else 0.0
    items = [
        Item(
            "H3 の階層",
            _ok(ratio >= w["headings"]["h3_per_h2_min"]),
            f"H3 {n3} 個 ÷ H2 {n2} 個 = {ratio:.1f}（{w['headings']['h3_per_h2_min']} 以上）",
        )
    ]
    f = w["faq"]
    faq = qtext.faq_blocks(html, f["heading_pattern"])
    if f["required"] or faq is not None:
        if faq is None:
            items.append(Item("よくある質問", "NG", "見出し（H2）が無い: " + f["heading_pattern"]))
        else:
            items.append(
                Item(
                    "よくある質問",
                    _ok(len(faq) >= f["min_questions"]),
                    f"{len(faq)} 問（{f['min_questions']} 問以上）",
                )
            )
            bad = [q for q, ans in faq if not q.rstrip().endswith(("？", "?")) or not ans]
            items.append(
                Item(
                    "よくある質問の書式",
                    _ok(not bad),
                    "質問は H3 で末尾「？」・直後に回答の段落"
                    if not bad
                    else f"{len(bad)} 問が書式に合わない",
                    bad,
                )
            )
    strongs = [t.get_text(strip=True) for t in s.find_all(["strong", "b"])]
    strongs = [t for t in strongs if t not in ("Q", "A", "Q.", "A.")]
    chars = max(1, len(qtext.compact(body)))
    per = len(strongs) / chars * 1000
    avg = sum(map(len, strongs)) / len(strongs) if strongs else 0.0
    st = w["strong"]
    items.append(
        Item(
            "強調の密度",
            _ok(st["per_1000_min"] <= per <= st["per_1000_max"]),
            f"千字あたり {per:.2f} 個（{st['per_1000_min']}〜{st['per_1000_max']}・{len(strongs)} 個）",
        )
    )
    items.append(
        Item(
            "強調の長さ",
            _ok(st["avg_chars_min"] <= avg <= st["avg_chars_max"]),
            f"平均 {avg:.1f} 字（{st['avg_chars_min']}〜{st['avg_chars_max']}）",
            [t for t in strongs if len(t) > st["avg_chars_max"] * 2][:10],
        )
    )
    items.append(
        Item(
            "表",
            "参考",
            f"{len(s.find_all('table'))} 個（上位ページの中央値 {x.design.top.bands['table_count'].median}）",
        )
    )
    return items


# ── 独自性 ─────────────────────────────────


def originality(x: Inputs, body: str) -> list[Item]:
    u = x.writing["uniqueness"]
    a, c = x.article, x.company
    norm = [normalize(t) for _, t in x.top_texts]
    items: list[Item] = []
    if not norm:
        items.append(Item("独自性", "NG", "比べる上位ページが無い（design の serp/）。設計を作り直す"))
    else:
        ex = exclude_words(c, a.keyword)
        runs = [stats.unique_share(body, norm[:i] + norm[i + 1 :], x.stop, ex) for i in range(len(norm))]
        share = round(sum(r[0] for r in runs) / len(runs), 1)
        own = stats.unique_share(body, norm, x.stop, ex)[1]
        status: Status = _ok(share >= u["min_share"]) if u["gate"] else "参考"
        items.append(
            Item(
                "独自性",
                status,
                f"{share}%（下限 {u['min_share']}%・上位ページに出てこない語の割合。社名と KW の語は除く）"
                + ("" if u["gate"] else "。合否には使わない（writing.yaml の uniqueness.gate）"),
                own[:20],
            )
        )
    known = {f.id for f in c.facts}
    n = len(set(a.facts_used) & known)
    items.append(Item("使った事実の数", _ok(n >= u["min_facts"]), f"{n} 件（{u['min_facts']} 件以上）"))
    need = x.writing["original"]["min_topics"]
    if x.plan is None:
        items.append(Item("独自の話題", "NG", "plan.yaml が無い・読めない。独自の話題を確かめられない"))
        return items
    by_id = {f.id: f for f in c.facts}
    nb = normalize(body)
    written: list[str] = []
    missing: list[str] = []
    for o in x.plan.original_topics:
        # 根拠の事実が本文に書かれているか：値のある事実は値がすべて本文にあること、
        # 値の無い事実は上位ページに無い語の半分以上が本文にあること
        have = _approved(x)
        ok_facts = sum(1 for oid in o.originals if oid in have and _written(have[oid], body, x))
        for fid in o.facts:
            f = by_id.get(fid)
            if f is None:
                continue
            if f.values:
                ok = all(qtext.norm_value(v) in qtext.norm_value(body) for v in f.values)
            else:
                nw = stats.novel_words_set(f.statement, norm, x.stop, exclude_words(c, a.keyword))
                ok = bool(nw) and sum(1 for w in nw if normalize(w) in nb) * 2 >= len(nw)
            ok_facts += ok
        (written if ok_facts else missing).append(o.topic)
    items.append(
        Item(
            "独自の話題",
            _ok(len(written) >= need and not missing),
            f"本文にある {len(written)} 件（{need} 件以上）"
            + ("" if not missing else f"・本文に無い {len(missing)} 件"),
            missing,
        )
    )
    return items


# ── 独自のネタ・解決策 ─────────────────────────


def _approved(x: Inputs) -> dict[str, OriginalItem]:
    if x.originals is None or not x.originals.approved:
        return {}
    return {o.id: o for o in x.originals.items}


def _recall(want: set[str], text: str) -> float:
    if not want:
        return 0.0
    return len(want & qtext.cjk_bigrams(text)) / len(want)


def _story(o: OriginalItem, sents: list[str], x: Inputs) -> list[int]:
    """独自のネタを書いた文の位置（書かれていなければ空）。値を並べただけの文は書いたと扱わない。
    - お客様の声：言葉（quote）がそのままある文
    - 値のあるネタ：値がすべて本文にあり、値のある文とその前後の文に、ネタの文章の漢字・カタカナの
      2字組が writing.yaml の original.recall_with_values 以上ある。その範囲の文
    - 値の無いネタ：連続する3文のうち、2字組が original.recall_no_values 以上ある範囲の文
    社名と対応地域の語は、どの記事にも出てくるので数えない。言い換えても漢字・カタカナの語は残りやすい。"""
    cfg = x.writing["original"]
    if o.kind == "voice":
        q = compact_norm(o.quote)
        return [i for i, t in enumerate(sents) if q and q in compact_norm(t)]
    want = qtext.cjk_bigrams(o.text()) - qtext.cjk_bigrams(" ".join([x.company.name, *x.company.areas]))
    if o.values:
        if not all(qtext.has_value(" ".join(sents), v) for v in o.values):
            return []
        idx = [i for i, t in enumerate(sents) if any(qtext.has_value(t, v) for v in o.values)]
        win = sorted({j for i in idx for j in range(max(0, i - 1), min(len(sents), i + 2))})
        ok = _recall(want, " ".join(sents[j] for j in win)) >= cfg["recall_with_values"]
        return win if ok else []
    best, at = 0.0, 0
    for i in range(len(sents)):
        r = _recall(want, " ".join(sents[i : i + 3]))
        if r > best:
            best, at = r, i
    return list(range(at, min(len(sents), at + 3))) if best >= cfg["recall_no_values"] else []


def _written(o: OriginalItem, text: str, x: Inputs) -> bool:
    return bool(_story(o, qtext.sentences(text), x))


def _planned(plan: Plan) -> list[str]:
    ids = [i for t in plan.original_topics for i in t.originals]
    if plan.solution:
        ids = [*plan.solution.originals, *ids]
    return list(dict.fromkeys(ids))


def original_sentence_share(x: Inputs, body: str, used: list[OriginalItem]) -> tuple[float, list[str]]:
    """本文の文のうち、独自のネタを書いた文（_story の範囲）の字数の割合。
    見出しと、事実だけの文は数えない。"""
    sents = qtext.sentences(qtext.prose_text(x.article.html))
    total = sum(len(t) for t in sents)
    idx = sorted({i for o in used for i in _story(o, sents, x)})
    hit = [sents[i] for i in idx]
    return (round(100 * sum(len(t) for t in hit) / total, 1) if total else 0.0), hit


def originals(x: Inputs, body: str) -> list[Item]:
    cfg = x.writing["original"]
    a = x.article
    have = _approved(x)
    if not have:
        why = x.originals_error or (
            "originals.yaml が無い"
            if x.originals is None
            else "originals.yaml が未承認（approved: true が無い）"
        )
        return [Item("独自のネタ", "NG", why + "。工程1で取材シートから整理し、使う人の承認をもらう")]
    items: list[Item] = []
    unknown = [i for i in a.originals_used if i not in have]
    items.append(
        Item(
            "使った独自のネタの id",
            _ok(not unknown),
            "すべて originals.yaml にある" if not unknown else "無い id: " + ", ".join(unknown),
            unknown,
        )
    )
    used = [have[i] for i in dict.fromkeys(a.originals_used) if i in have]
    not_written = [o.id for o in used if not _written(o, body, x)]
    planned = _planned(x.plan) if x.plan else []
    not_listed = [i for i in planned if i not in a.originals_used]
    exp = [o.id for o in used if o.kind in EXPERIENCE_KINDS and o.id not in not_written]
    ok_n = len(used) - len(not_written)
    problems = []
    if not_written:
        problems.append("本文に無い: " + ", ".join(not_written))
    if not_listed:
        problems.append("plan.yaml で使うとしたのに originals_used に無い: " + ", ".join(not_listed))
    if ok_n < cfg["min_items"]:
        problems.append(f"本文にある独自のネタが {ok_n} 件（{cfg['min_items']} 件以上）")
    if cfg["require_experience"] and not exp:
        problems.append("経験の種類（case・voice・opinion・method）が本文に無い")
    items.append(
        Item(
            "独自のネタの反映",
            _ok(not problems),
            f"本文にある {ok_n} 件・うち経験 {len(exp)} 件" if not problems else "。".join(problems),
            [*not_written, *not_listed],
        )
    )
    data = [o for o in used if o.kind == "data" and o.id not in not_written]
    if data:
        # 自社のデータは、どう数えたか（集計の範囲・期間・件数）を本文に書く（Google の「どうやって」）
        lost = [
            f"{o.id}: {n}" for o in data for n in qtext.scope_numbers(o.basis) if not qtext.has_value(body, n)
        ]
        items.append(
            Item(
                "自社データの集計の範囲",
                _ok(not lost),
                "集計の範囲（期間・件数）を本文に書いている"
                if not lost
                else "本文に無い集計の範囲の数字がある（basis の期間・件数を書く）",
                lost,
            )
        )
    share, hit = original_sentence_share(x, body, [o for o in used if o.id not in not_written])
    need = round(100 * cfg["sentence_share"], 1)
    items.append(
        Item(
            "独自のネタの文の割合",
            _ok(share >= need),
            f"{share}%（下限 {need}%・本文の文のうち、独自のネタを書いた文の字数の割合）",
            hit[:10],
        )
    )
    # 「」の言葉は作り話になりやすい。独自のネタ・事実・claims にある言葉だけを引用にする
    sources = [
        compact_norm(t)
        for t in [
            *(o.text() for o in have.values()),
            *(f.statement for f in x.company.facts),
            *(cl.text for cl in a.claims),
        ]
    ]
    bad = [
        q
        for q in qtext.quotes(body, cfg["quote_min_chars"])
        if not any(compact_norm(q) in t for t in sources)
    ]
    items.append(
        Item(
            "引用の出どころ",
            _ok(not bad),
            f"{cfg['quote_min_chars']} 字以上の「」の言葉はすべて独自のネタ・事実・claims にある"
            if not bad
            else f"{len(bad)} 件が独自のネタ・事実・claims に無い（作った言葉を引用にしない）",
            bad,
        )
    )
    return items


def compact_norm(t: str) -> str:
    return qtext.compact(qtext.norm_value(t)).strip("。、")


def people(x: Inputs, body: str) -> list[Item]:
    """著者・監修者の表示（誰が書いたか）。名前と肩書きが本文にあること。"""
    a = x.article
    by = {p.id: p for p in x.company.people}
    required = x.writing["author"]["required"]
    cb = qtext.compact(body)
    items: list[Item] = []
    for label, pid, need in (("著者の表示", a.author, required), ("監修者の表示", a.supervisor, False)):
        if not pid:
            if need:
                items.append(
                    Item(label, "NG", "article.json に author が無い（company.yaml の people の id）")
                )
            continue
        p = by.get(pid)
        if p is None:
            items.append(Item(label, "NG", f"company.yaml の people に無い: {pid}"))
            continue
        lost = [v for v in (p.name, p.role) if qtext.compact(v) not in cb]
        items.append(
            Item(
                label,
                _ok(not lost),
                f"{p.name}（{p.role}）を本文に書いている" if not lost else "本文に無い: " + "・".join(lost),
                lost,
            )
        )
    return items


def freshness(x: Inputs) -> list[Item]:
    """記事で使った事実・独自のネタ・著者の出典の確認日が古くないか。"""
    a, c = x.article, x.company
    max_age = x.writing["freshness"]["max_age_days"]
    used: set[str] = set()
    facts = {f.id: f for f in c.facts}
    used |= {facts[i].source for i in a.facts_used if i in facts}
    used |= {o.source for o in _approved(x).values() if o.id in set(a.originals_used)}
    people = {p.id: p for p in c.people}
    used |= {people[i].source for i in (a.author, a.supervisor) if i in people}
    now = paths_today()
    old = [
        f"{s.id}: {s.checked_at.isoformat()}（{(now - s.checked_at).days} 日前）"
        for s in c.sources
        if s.id in used and (now - s.checked_at).days > max_age
    ]
    return [
        Item(
            "出典の確認日",
            _ok(not old),
            f"記事で使った出典はすべて {max_age} 日以内に確かめている"
            if not old
            else f"{len(old)} 件が {max_age} 日より前の確認。"
            "確かめ直して company.yaml の checked_at を更新する",
            old,
        )
    ]


def solution(x: Inputs, body: str) -> list[Item]:
    cfg = x.writing["solution"]
    if x.plan is None:
        return [Item("解決策", "NG", "plan.yaml が無い・読めない。解決策を確かめられない")]
    sol = x.plan.solution
    if sol is None:
        return (
            [Item("解決策", _ok(not cfg["required"]), "plan.yaml に solution が無い")]
            if cfg["required"]
            else []
        )
    items: list[Item] = []
    section = qtext.h2_section(x.article.html, sol.h2)
    items.append(
        Item(
            "解決策の見出し",
            _ok(section is not None),
            f"「{sol.h2}」がある"
            if section is not None
            else f"plan.yaml の solution.h2「{sol.h2}」の H2 が本文に無い",
        )
    )
    have = _approved(x)
    text = section or ""
    base = [have[i] for i in sol.originals if i in have]
    inside = [o for o in base if _written(o, text, x)]
    missing = [o.id for o in base if o not in inside] + [i for i in sol.originals if i not in have]
    exp = [o for o in inside if o.kind in EXPERIENCE_KINDS]
    ok = len(inside) >= cfg["min_originals"] and not missing and (exp or not cfg["require_experience"])
    items.append(
        Item(
            "解決策の独自のネタ",
            _ok(bool(ok)),
            f"解決策の見出しの範囲に {len(inside)} 件・うち経験 {len(exp)} 件"
            + ("" if not missing else "。範囲に無い: " + ", ".join(missing))
            + ("" if exp or not cfg["require_experience"] else "。経験の種類が無い"),
            missing,
        )
    )
    if cfg["require_evidence"]:
        nums = [
            v for o in inside for v in o.values if any(ch.isdigit() for ch in v) and qtext.has_value(text, v)
        ]
        own = [compact_norm(o.text()) for o in base]
        quoted = [q for q in qtext.quotes(text, 6) if any(compact_norm(q) in t for t in own)]
        items.append(
            Item(
                "解決策の根拠の形",
                _ok(bool(nums or quoted)),
                f"独自のネタの数字 {len(nums)} 件・独自のネタの言葉の引用 {len(quoted)} 件"
                + ("" if nums or quoted else "。具体的な数字か、話した人の言葉を「」で入れる")
                + ("" if not (nums and quoted) else "（両方そろっている）"),
                [*nums, *quoted],
            )
        )
    if cfg["answer_in_lead"]:
        lead = normalize(qtext.lead_text(x.article.html))
        words = sorted(vocab.words_of(sol.answer, x.stop))
        hit = [w for w in words if normalize(w) in lead]
        good = bool(words) and len(hit) * 2 >= len(words)
        status: Status = _ok(good) if cfg["answer_in_lead_gate"] else "参考"
        items.append(
            Item(
                "結論の先出し",
                status,
                f"solution.answer の語のうち導入文にある {len(hit)}/{len(words)} 語"
                + (
                    ""
                    if cfg["answer_in_lead_gate"]
                    else "。合否には使わない（writing.yaml の solution.answer_in_lead_gate）"
                ),
                [w for w in words if w not in hit][:20],
            )
        )
    return items


# ── 上位ページとの関係 ─────────────────────────


def top_pages(x: Inputs, body: str) -> list[Item]:
    t = x.writing["top_pages"]
    items: list[Item] = []
    mine = qtext.shingles(body, x.writing["similarity"]["shingle_chars"])
    runs = qtext.shingles(body, t["copy_run_chars"])
    worst, copied = ("", 0.0), []
    for url, text in x.top_texts:
        if mine:
            r = len(mine & qtext.shingles(text, x.writing["similarity"]["shingle_chars"])) / len(mine)
            if r > worst[1]:
                worst = (url, r)
        same = runs & qtext.shingles(text, t["copy_run_chars"])
        copied += [f"{url}: {s}" for s in sorted(same)[:3]]
    if not x.top_texts:
        items.append(Item("上位ページからの転載", "NG", "比べる上位ページが無い。設計を作り直す"))
    else:
        st: Status = (
            "NG" if copied or worst[1] >= t["copy_ng"] else ("参考" if worst[1] >= t["copy_warn"] else "OK")
        )
        detail = f"重なり最大 {worst[1]:.1%}（{worst[0]}・不合格 {t['copy_ng']:.0%} 以上）"
        if copied:
            detail += f"・{t['copy_run_chars']} 字以上の同じ連なり {len(copied)} 箇所"
        items.append(Item("上位ページからの転載", st, detail, copied))
    pages = {u: normalize(tx) for u, tx in x.top_texts}
    cited = [cl for cl in x.article.claims if cl.source in pages]
    unchecked = [cl.source for cl in x.article.claims if cl.source not in pages]
    bad = []
    for cl in cited:
        nums = {v for vals in qtext.checkable_numbers(cl.text).values() for v in vals}
        page_nums = {v for vals in qtext.checkable_numbers(pages[cl.source]).values() for v in vals}
        if nums - page_nums:
            bad.append(f"{cl.text} ← {cl.source}")
    if cited:
        items.append(
            Item("出典ページとの照合", _ok(not bad), f"{len(cited)} 件を保存した上位ページと照合", bad)
        )
    if unchecked:
        items.append(
            Item(
                "出典ページの中身",
                "未実施",
                "保存していないページは中身を確かめていない。開いて確かめる",
                unchecked,
            )
        )
    return items


def benchmark(x: Inputs, body: str) -> list[Item]:
    """上位ページとの比較（合否には使わない）。"""
    top, rows = x.design.top, x.design.vocabulary
    hi, mid = stats.coverage(rows, x.article.title + body)
    att = stats.attainment(rows, top.shares, body)
    mine = stats.measure_html("", x.company.site_url or "", body_html=x.article.html)
    mine["title_chars"] = float(len(x.article.title))
    mine["meta_chars"] = float(len(x.article.meta_description))
    outside = []
    for k, b in top.bands.items():
        v = mine[k]
        if v < b.low:
            outside.append(f"{stats.MEASURES[k]} {v:g}（範囲 {b.low}〜{b.high}・少ない）")
        elif v > b.high:
            outside.append(f"{stats.MEASURES[k]} {v:g}（範囲 {b.low}〜{b.high}・多い）")
    return [
        Item(
            "共起語の網羅率",
            "参考",
            f"高頻度の語 {hi}%（上位ページ自身 {top.coverage_high}%）"
            f"・中頻度の語 {mid}%（{top.coverage_mid}%）",
        ),
        Item(
            "共起語の頻度",
            "参考",
            f"達成度 {att}%（上位ページ自身の中央値 {top.attainment}%）。語を差し込まない",
        ),
        Item("上位ページとの構造の比較", "参考", f"範囲の外 {len(outside)} 項目", outside),
    ]


# ── 同じ会社の記事・親記事との関係 ───────────────────────

_SKIP_HEAD = re.compile(r"(よくある|FAQ|Q&A|まとめ|お問い合わせ|ご相談|ご予約|ご連絡)")


def relations(x: Inputs, body: str) -> list[Item]:
    a = x.article
    s = qtext.soup(a.html)
    heads = [h.get_text(" ", strip=True) for h in s.find_all("h2")]
    content = [h for h in heads if len(h) >= 6 and not _SKIP_HEAD.search(h)]
    items: list[Item] = []
    rel = x.design.relation
    if rel.verdict == "子記事" and rel.parent:
        if rel.parent.url.startswith("http"):
            linked = any(
                isinstance(t.get("href"), str)
                and str(t.get("href")).rstrip("/") == rel.parent.url.rstrip("/")
                for t in s.find_all("a")
            )
            items.append(
                Item(
                    "親記事へのリンク",
                    _ok(linked),
                    "ある" if linked else f"子記事なので必須: {rel.parent.url}",
                )
            )
        dup = relation_mod.overlapping_headings(content, rel.parent.headings)
        items.append(Item("親記事と同じ見出し", _ok(not dup), "なし" if not dup else f"{len(dup)} 個", dup))
        if x.parent_text:
            sim = difflib.SequenceMatcher(None, body[:6000], x.parent_text[:6000], autojunk=False).ratio()
            items.append(
                Item(
                    "親記事との本文の近さ",
                    _ok(sim < relation_mod.SIM_BODY_MAX),
                    f"{sim:.2f}（{relation_mod.SIM_BODY_MAX} 未満）",
                )
            )
    shared = []
    for sib in x.siblings:
        dup = relation_mod.overlapping_headings(
            content, [h for h in sib.headings if not _SKIP_HEAD.search(h)]
        )
        if len(dup) >= 2:
            shared.append(f"{sib.title or sib.url}: {'・'.join(dup[:3])}")
    items.append(
        Item(
            "同じ会社の記事と同じ見出し",
            _ok(not shared),
            "なし（2つ以上重なる記事）" if not shared else f"{len(shared)} 本と重なる",
            shared,
        )
    )
    same = [name for name, t in x.titles_elsewhere if normalize(t) == normalize(a.title)]
    items.append(
        Item(
            "タイトルの重複", _ok(not same), "なし" if not same else "同じタイトル: " + ", ".join(same), same
        )
    )
    return items


def shared_text(x: Inputs, body: str) -> list[Item]:
    """他の記事と同じ段落（合否に使う）・同じ会社の記事と同じ文（参考）・workspace の他社名。"""
    s = qtext.soup(x.article.html)
    paras = {qtext.compact(p.get_text()) for p in s.find_all("p")}
    paras = {p for p in paras if len(p) >= 40}
    lines: dict[str, str] = {}
    for name, other in x.others:
        for line in other.splitlines():
            c = qtext.compact(line)
            if len(c) >= 40:
                lines.setdefault(c, name)
    same = [f"{lines[p]}: {p[:30]}…" for p in sorted(paras) if p in lines]
    items = [
        Item(
            "他の記事と同じ段落",
            _ok(not same),
            "なし（40字以上の段落）" if not same else f"{len(same)} 段落が他の記事と同じ",
            same,
        )
    ]
    sib_sents: dict[str, str] = {}
    for sib_name, sib_text in x.sibling_texts:
        for sent in qtext.sentences(sib_text):
            if len(sent) >= 30:
                sib_sents.setdefault(sent, sib_name)
    reused = [f"{sib_sents[t]}: {t[:30]}…" for t in qtext.sentences(body) if len(t) >= 30 and t in sib_sents]
    if reused:
        items.append(Item("同じ会社の記事と同じ文", "参考", f"{len(reused)} 文。言い回しを変える", reused))
    nb = normalize(body + x.article.title)
    names = sorted({n for n in x.other_company_names if len(n) >= 4 and normalize(n) in nb})
    items.append(
        Item(
            "他社名（workspace の他の企業）",
            _ok(not names),
            "なし" if not names else "あり: " + "・".join(names),
            names,
        )
    )
    return items


def required_terms(x: Inputs, body: str) -> list[Item]:
    terms = x.rules.required_terms
    if not terms:
        return []
    nb = normalize(body + x.article.title)
    miss = [t for t in terms if normalize(t) not in nb]
    return [
        Item(
            "必ず入れる語",
            "参考",
            f"{len(terms) - len(miss)}/{len(terms)} 語。足りない語は話題として自然に入れる",
            miss,
        )
    ]


def prose_candidates(x: Inputs, body: str) -> list[Item]:
    found = qtext.prose_defects(qtext.prose_text(x.article.html)) + qtext.paragraph_defects(x.article.html)
    if not found:
        return []
    return [Item("文章の気になる箇所", "参考", f"{len(found)} 件。読み直して直すか判断する", found)]


def run_all(x: Inputs, cfg: kwfilter.FilterConfig) -> list[Item]:
    body = qtext.plain(x.article.html)
    items: list[Item] = []
    items += prose(x, body)
    items += prose_candidates(x, body)
    items += form(x, body)
    items += structure(x, body)
    items += plan_match(x)
    items += facts(x, body)
    items += originality(x, body)
    items += originals(x, body)
    items += solution(x, body)
    items += people(x, body)
    items += freshness(x)
    items += prohibitions(x, body, cfg)
    items += required_terms(x, body)
    items += variety(x, body)
    items += similarity(x, body)
    items += top_pages(x, body)
    items += shared_text(x, body)
    items += relations(x, body)
    items += links(x)
    items += benchmark(x, body)
    return items
