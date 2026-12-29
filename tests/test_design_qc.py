"""工程4〜6（設計・執筆・QC）のテスト。

同梱のデモが QC に合格することと、項目ごとに「その項目だけを崩した記事」がその項目で落ちることを確かめる。
合格するだけでは関門が効いている証拠にならないため。
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from click.testing import CliRunner

from kiji_agent.article import service as article
from kiji_agent.cli import main
from kiji_agent.db import service as db
from kiji_agent.design import pages as dpages
from kiji_agent.design import service as design
from kiji_agent.design import vocab
from kiji_agent.kw import service as kw
from kiji_agent.kw.models import HistoryEntry
from kiji_agent.paths import company_dir, repo_root
from kiji_agent.qc import service as qc
from kiji_agent.qc import text as qtext

KEY = db.DEMO_KEY
KW = "浴室リフォーム 費用"
SERP = repo_root() / "examples/demo/serp/bath-cost"


def _approve_kw(root: Path, keyword: str = KW, approved: bool = True) -> None:
    d = company_dir(KEY, root)
    (d / "seeds.yaml").write_text(
        yaml.safe_dump(
            {"approved": True, "seeds": [{"keyword": "浴室リフォーム", "reason": "主力"}]}, allow_unicode=True
        ),
        "utf-8",
    )
    kw.ideas_from_sample(KEY, root=root)
    kw.filter_candidates(KEY, root=root)
    p = d / "keywords.yaml"
    data = yaml.safe_load(p.read_text("utf-8"))
    for c in data["candidates"]:
        if c["keyword"] == keyword:
            c["status"] = "selected"
            c["reason"] = "費用の検索意図が明確で、料金の事実がある"
        else:
            c["status"] = "rejected"
            c["reason"] = "今回は記事にしない"
    data["approved"] = approved
    p.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), "utf-8")


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    db.init_demo(root=tmp_path)
    db.build(KEY, root=tmp_path)
    _approve_kw(tmp_path)
    design.build_demo(KEY, KW, root=tmp_path)
    article.sample(KEY, KW, root=tmp_path)
    return tmp_path


def _adir(root: Path) -> Path:
    return design.article_dir(KEY, KW, root)


def _edit(root: Path, fn: Callable[[dict[str, Any]], None]) -> None:
    p = _adir(root) / "article.json"
    a = json.loads(p.read_text("utf-8"))
    fn(a)
    p.write_text(json.dumps(a, ensure_ascii=False), "utf-8")


def _append(root: Path, html: str) -> None:
    _edit(root, lambda a: a.update(html=str(a["html"]) + html))


def _ng(root: Path) -> set[str]:
    return set(qc.run(KEY, KW, root=root)["ng"])


# ── デモが通ること ─────────────────────────────


def test_demo_passes_qc_offline(ws: Path) -> None:
    r = qc.run(KEY, KW, root=ws)
    assert r["passed"], r["ng"]
    assert r["not_run"] == ["リンクの到達"]  # ネットワークの確認は合格扱いにしない
    saved = json.loads((_adir(ws) / "qc.json").read_text("utf-8"))
    assert saved["passed"] is True
    assert design.check(KEY, KW, root=ws)["ok"]
    assert article.validate(KEY, KW, root=ws)["ok"]


def test_demo_design_has_enough_vocabulary_and_skips_thin_page(ws: Path) -> None:
    d = design.load_design(_adir(ws))
    assert len(d.vocabulary) >= 60
    words = {r.word for r in d.vocabulary}
    assert {"ユニットバス", "在来工法", "補助金", "給湯器"} <= words
    skipped = [p for p in d.pages if not p.used]
    assert len(skipped) == 1 and "400" in skipped[0].skip_reason
    md = (_adir(ws) / "design.md").read_text("utf-8")
    assert "外部サイトの文章" in md
    assert "当社のリンク" not in md  # 使わないページの本文は design.md に出さない


def test_preview_strips_active_content(ws: Path) -> None:
    _append(ws, '<script>alert(1)</script><p onclick="x()">a</p><a href="javascript:x()">b</a>')
    out = Path(article.preview(KEY, KW, root=ws)["preview"]).read_text("utf-8")
    assert "<script>alert" not in out and "onclick" not in out and "javascript:" not in out
    assert 'name="robots" content="noindex"' in out


# ── 関門 ──────────────────────────────────


def test_design_requires_approved_selected_kw(tmp_path: Path) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    for r in (a, b):
        db.init_demo(root=r)
        db.build(KEY, root=r)
    _approve_kw(a, approved=False)
    with pytest.raises(kw.NotApprovedError, match="未承認"):
        design.build_demo(KEY, KW, root=a)
    _approve_kw(b, keyword="ユニットバス 交換 費用")  # 別の KW だけを選んで承認
    with pytest.raises(kw.NotApprovedError, match="選定 KW に無い"):
        design.build_demo(KEY, KW, root=b)


def test_design_refuses_thin_input(ws: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    src = tmp_path_factory.mktemp("serp")
    m = json.loads((SERP / "manifest.json").read_text("utf-8"))
    m["pages"] = m["pages"][:2]
    (src / "manifest.json").write_text(json.dumps(m, ensure_ascii=False), "utf-8")
    for p in m["pages"]:
        shutil.copyfile(SERP / p["file"], src / p["file"])
    with pytest.raises(design.ThinDesignError, match="上位ページが 2 件"):
        design.build(KEY, KW, from_dir=src, root=ws)


def test_manifest_cannot_point_outside(tmp_path: Path) -> None:
    (tmp_path / "manifest.json").write_text(
        json.dumps({"keyword": KW, "pages": [{"rank": 1, "url": "https://a.example/", "file": "../x.html"}]}),
        "utf-8",
    )
    with pytest.raises(ValueError, match="外を指している"):
        dpages.load_dir(tmp_path)


def test_qc_without_article_is_an_error(ws: Path) -> None:
    (_adir(ws) / "article.json").unlink()
    with pytest.raises(qc.QcInputError, match=r"article\.json が無い"):
        qc.run(KEY, KW, root=ws)


# ── 項目ごとに落ちること ─────────────────────────


def test_word_salad_fails_prose(ws: Path) -> None:
    words = ["浴室", "費用", "相場", "ユニットバス", "見積もり", "工事", "交換", "業者"]
    salad = "".join(
        "<p>" + "。".join("、".join(words[(i + j) % 8 : (i + j) % 8 + 3]) for j in range(12)) + "。</p>"
        for i in range(8)
    )
    _append(ws, salad)
    assert {"です/ます率", "読点の間隔"} <= _ng(ws)


def test_unsourced_phone_and_price(ws: Path) -> None:
    _append(ws, "<p>お電話は000-111-2222で受け付けています。全国の平均は98万円ほどです。</p>")
    r = qc.run(KEY, KW, root=ws)
    assert set(r["ng"]) == {"出典の無い数字"}
    item = next(i for i in r["items"] if i["name"] == "出典の無い数字")
    assert "電話: 0001112222" in item["evidence"] and "金額: 98万円" in item["evidence"]


def test_claim_with_source_covers_a_number(ws: Path) -> None:
    def add(a: dict[str, object]) -> None:
        a["html"] = str(a["html"]) + "<p>住まいの調査会の調べでは、平均は98万円ほどでした。</p>"
        a["claims"] = [
            {
                "text": "98万円",
                "source": "https://stat.example.jp/bath-survey/",
                "source_name": "住まいの調査会",
            }
        ]

    _edit(ws, add)
    r = qc.run(KEY, KW, root=ws)
    assert r["passed"], r["ng"]
    assert "出典ページの中身" in r["not_run"]  # 保存していない出典は確かめていないと示す


def test_claim_citing_a_saved_top_page_is_checked_against_it(ws: Path) -> None:
    def add(a: dict[str, object]) -> None:
        a["html"] = str(a["html"]) + "<p>example.net の記事によれば、平均は98万円ほどでした。</p>"
        a["claims"] = [
            {
                "text": "98万円",
                "source": "https://www.example.net/bath/cost/",
                "source_name": "example.net の記事",
            }
        ]

    _edit(ws, add)  # 保存した上位ページに 98万円 は書かれていない
    assert _ng(ws) == {"出典ページとの照合"}


def test_fact_values_must_appear(ws: Path) -> None:
    _edit(ws, lambda a: a.update(facts_used=[*list(a["facts_used"]), "founded"]))
    assert _ng(ws) == {"使った事実の値"}
    _edit(ws, lambda a: a.update(facts_used=["no-such-fact"]))
    assert "使った事実の id" in _ng(ws)


@pytest.mark.parametrize(
    ("html", "item"),
    [
        ("<p>当社は業界最安の価格でご提案しています。</p>", "使わない表現"),
        ("<p>外壁塗装もあわせてご相談いただけます。</p>", "扱わない話題"),
        ("<script>x()</script>", "使えないタグ"),
        ('<p style="color:red">色を付けた段落です。読みやすさのために書いています。</p>', "危ない属性"),
        ('<p><a href="https://other.example/">参考になるページ</a>もご覧ください。</p>', "外部へのリンク"),
        ('<p><a href="https://www.example.com/no-such/">別の記事</a>もご覧ください。</p>', "自社 URL の実在"),
        ('<p><a href="/blog/">別の記事</a>もご覧ください。</p>', "リンクの形"),
    ],
)
def test_single_item_fails(ws: Path, html: str, item: str) -> None:
    _append(ws, html)
    assert _ng(ws) == {item}


SALAD_WORDS = ["浴室", "費用", "相場", "ユニットバス", "見積もり", "工事", "交換", "業者", "グレード", "解体"]


@pytest.mark.parametrize(
    "html",
    [
        "<p>" + "、".join(SALAD_WORDS * 3) + "</p>",  # 読点で並べただけ
        "<p>" + " ".join(SALAD_WORDS * 2) + "</p>",  # 空白で並べただけ
    ],
)
def test_single_salad_paragraph_fails(ws: Path, html: str) -> None:
    _append(ws, html)
    r = qc.run(KEY, KW, root=ws)
    assert set(r["ng"]) == {"語の羅列の段落"}  # 記事全体の平均では見逃す量でも落とす


def test_enumeration_inside_a_sentence_passes(ws: Path) -> None:
    _append(
        ws,
        "<p>浴室、キッチン、トイレ、洗面台、給湯器、窓、換気扇、手すりまで、まとめてご相談いただけます。</p>",
    )
    assert _ng(ws) == set()


def test_contradicting_warranty_and_counts(ws: Path) -> None:
    _append(
        ws,
        "<p>施工部分には最長20年の工事保証を付けています。満足度は98%で、3,000人にご利用いただきました。</p>",
    )
    r = qc.run(KEY, KW, root=ws)
    assert set(r["ng"]) == {"出典の無い数字"}
    ev = next(i for i in r["items"] if i["name"] == "出典の無い数字")["evidence"]
    assert "保証の年数: 20年" in ev and "件数・人数: 3000人" in ev
    ref = next(i for i in r["items"] if i["name"] == "照合していない数字")
    assert ref["status"] == "参考" and "98%" in ref["evidence"]


def test_claim_text_must_appear_in_body(ws: Path) -> None:
    _edit(
        ws, lambda a: a.update(claims=[{"text": "98万円", "source": "https://stat.example.jp/bath-survey/"}])
    )
    assert _ng(ws) == {"出典の記述が本文にあるか", "出典の明示"}


def test_other_brands_fail_and_known_names_are_only_flagged(ws: Path) -> None:
    rp = company_dir(KEY, ws) / "rules.yaml"
    rules = yaml.safe_load(rp.read_text("utf-8"))
    rules["other_brands"] = ["ライバル工務店"]
    rp.write_text(yaml.safe_dump(rules, allow_unicode=True), "utf-8")
    _append(ws, "<p>ニトリの商品と比べて選ぶ方もいらっしゃいます。</p>")
    r = qc.run(KEY, KW, root=ws)
    assert r["passed"]
    assert next(i for i in r["items"] if i["name"] == "他社名の疑い")["evidence"] == ["ニトリ"]
    _append(ws, "<p>ライバル工務店の施工例と比べる方もいらっしゃいます。</p>")
    assert _ng(ws) == {"他社名"}


def test_title_length(ws: Path) -> None:
    _edit(ws, lambda a: a.update(title="浴室リフォームの費用"))
    assert _ng(ws) == {"タイトルの字数"}


def test_company_forbidden_tags(ws: Path) -> None:
    rp = company_dir(KEY, ws) / "rules.yaml"
    rules = yaml.safe_load(rp.read_text("utf-8"))
    rules["writing"] = {"forbidden_tags": ["ul", "li"]}
    rp.write_text(yaml.safe_dump(rules, allow_unicode=True), "utf-8")
    _append(ws, "<ul><li>箇条書きの項目です。読みやすさのために書いています。</li></ul>")
    assert _ng(ws) == {"使えないタグ"}


def test_missing_cta_fails(ws: Path) -> None:
    _edit(
        ws,
        lambda a: a.update(
            html=str(a["html"]).replace(
                'href="https://www.example.com/"', 'href="https://www.example.com/blog/bath-period/"'
            )
        ),
    )
    assert _ng(ws) == {"CTA"}


def test_near_duplicate_of_another_article(ws: Path) -> None:
    other = ws / "companies" / "other-co" / "articles" / "x"
    other.mkdir(parents=True)
    shutil.copyfile(_adir(ws) / "article.json", other / "article.json")
    assert _ng(ws) == {"他の記事との重なり", "タイトルの重複", "他の記事と同じ段落"}


def test_kw_used_by_another_company(ws: Path) -> None:
    d = ws / "companies" / "other-co"
    d.mkdir(parents=True)
    e = HistoryEntry(keyword="費用 浴室リフォーム", company="other-co", used_at="2026-12-01")
    (d / "kw_history.jsonl").write_text(e.model_dump_json() + "\n", "utf-8")
    assert _ng(ws) == {"KW の重複"}


def test_variety_fails_when_design_vocabulary_unused(ws: Path) -> None:
    p = _adir(ws) / "design.json"
    d = json.loads(p.read_text("utf-8"))
    d["vocabulary"] = [{"word": f"架空語{i:03d}", "hits": 9, "used_by": 100.0} for i in range(80)]
    p.write_text(json.dumps(d, ensure_ascii=False), "utf-8")
    assert _ng(ws) == {"共起語の種類"}


def test_live_links_reports_dead_link(ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fake(urls: list[str], client: httpx.Client | None = None) -> dict[str, int]:
        return {u: (404 if "bath-period" in u else 200) for u in urls}

    monkeypatch.setattr(qc, "live_status", fake)
    r = qc.run(KEY, KW, live_links=True, root=ws)
    assert r["ng"] == ["リンクの到達"] and r["not_run"] == []


def test_live_links_robots_blocked_is_not_run(ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(qc, "live_status", lambda urls, client=None: {u: -1 for u in urls})
    r = qc.run(KEY, KW, live_links=True, root=ws)
    assert r["passed"] and r["not_run"] == ["リンクの到達"]


def test_live_status_respects_robots() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private/")
        return httpx.Response(200, text="ok")

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        out = qc.live_status(["https://a.example/ok", "https://a.example/private/x"], client=c)
    assert out == {"https://a.example/ok": 200, "https://a.example/private/x": -1}


def test_load_urls_skips_disallowed_and_non_html() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /no/")
        if req.url.path == "/pdf":
            return httpx.Response(200, headers={"content-type": "application/pdf"}, content=b"%PDF")
        return httpx.Response(200, headers={"content-type": "text/html"}, text="<p>本文</p>")

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        out = dpages.load_urls(
            ["https://a.example/ok", "https://a.example/no/x", "https://a.example/pdf"],
            client=c,
            sleep=lambda _: None,
        )
    assert [o.skip_reason[:6] for o in out] == ["", "robots", "HTML で"]


# ── 数え上げ ────────────────────────────────


def test_checkable_numbers_normalizes_ranges() -> None:
    n = qtext.checkable_numbers(
        "費用は78〜135万円、別の例は110万円～180万円。電話 000-111-2222。"
        "2008年創業、1,200件、12名。工期4〜5日。"
    )
    assert n["金額"] == {"78万円", "135万円", "110万円", "180万円"}
    assert n["電話"] == {"0001112222"}
    assert n["西暦年"] == {"2008年"}
    assert n["件数・人数"] == {"1200件", "12名"}
    w = qtext.checkable_numbers("最長10年の工事保証。保証期間は5年です。3人家族でも、300人の実績。")
    assert w["保証の年数"] == {"10年", "5年"}
    assert w["件数・人数"] == {"300人"}


def test_prose_measure_separates_salad() -> None:
    prose = "浴室のリフォームは、工事の種類によって費用が変わります。見積もりの内訳を確かめると安心です。"
    salad = "浴室、費用、相場、見積もり、工事、交換、業者。"
    assert qtext.prose_measure(prose)[0] == 1.0
    assert qtext.prose_measure(salad)[1] < 5


def test_plain_breaks_only_between_blocks() -> None:
    t = qtext.plain("<p>当社では<strong>78万円が目安</strong>です。</p><h2>見出し</h2><p>次の段落です。</p>")
    assert t.splitlines() == ["当社では78万円が目安です。", "見出し", "次の段落です。"]


def test_vocab_merges_suffix() -> None:
    words = vocab.words_of("補助金を使って給湯器を交換しました。", vocab.load_stopwords())
    assert {"補助金", "給湯器"} <= words


def test_cli_qc_exit_codes(ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KIJI_WORKSPACE", str(ws))
    runner = CliRunner()
    ok = runner.invoke(main, ["qc", KEY, KW])
    assert ok.exit_code == 0, ok.output
    _append(ws, "<p>当社は業界最安です。</p>")
    bad = runner.invoke(main, ["qc", KEY, KW])
    assert bad.exit_code == 1
    assert json.loads(bad.output)["ng"] == ["使わない表現"]
    rules = runner.invoke(main, ["article", "rules", KEY])
    assert json.loads(rules.output)["title"]["max_chars"] == 45


# ── 構造・独自性・転載・記事どうしの関係（項目ごとに1つだけ崩す） ─────────────


def _html_replace(ws: Path, old: str, new: str, count: int = -1) -> None:
    def fn(a: dict[str, object]) -> None:
        h = str(a["html"])
        assert old in h, old
        a["html"] = h.replace(old, new, count)

    _edit(ws, fn)


def _plan_edit(ws: Path, fn: Callable[[dict[str, Any]], None]) -> None:
    p = _adir(ws) / "plan.yaml"
    data = yaml.safe_load(p.read_text("utf-8"))
    fn(data)
    p.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), "utf-8")


def _rules_override(ws: Path, override: dict[str, object]) -> None:
    rp = company_dir(KEY, ws) / "rules.yaml"
    rules = yaml.safe_load(rp.read_text("utf-8"))
    rules["writing"] = {"override": override}
    rp.write_text(yaml.safe_dump(rules, allow_unicode=True), "utf-8")


def test_title_must_contain_keyword_words(ws: Path) -> None:
    _edit(ws, lambda a: a.update(title="お風呂の工事の相場と内訳｜工事の種類別に見積もりの見方を解説"))
    assert _ng(ws) == {"タイトルの KW"}


def test_meta_description_too_short(ws: Path) -> None:
    _edit(ws, lambda a: a.update(meta_description="浴室リフォームの費用を解説します。"))
    assert _ng(ws) == {"メタ説明の字数"}


def test_unclosed_tag_is_counted_on_raw_html(ws: Path) -> None:
    _append(ws, "<p>閉じていない段落を最後に足して、数え方を確かめます。")
    assert _ng(ws) == {"タグの閉じ忘れ"}


def test_empty_paragraph(ws: Path) -> None:
    _append(ws, "<p> </p>")
    assert _ng(ws) == {"空の見出し・段落"}


def test_foreign_script(ws: Path) -> None:
    _html_replace(ws, "解説します。</p>", "解説します。저희는</p>", 1)
    assert _ng(ws) == {"日本語以外の文字"}


def test_flat_headings_fail_h3_ratio(ws: Path) -> None:
    def fn(a: dict[str, object]) -> None:
        h = str(a["html"])
        head, faq = h.split("<h2>よくあるご質問</h2>")
        a["html"] = (
            head.replace("<h3>", "<p><strong>").replace("</h3>", "</strong></p>")
            + "<h2>よくあるご質問</h2>"
            + faq
        )

    _edit(ws, fn)
    ng = _ng(ws)
    assert "H3 の階層" in ng and ng <= {"H3 の階層", "強調の密度", "強調の長さ"}


def test_missing_faq(ws: Path) -> None:
    _html_replace(ws, "<h2>よくあるご質問</h2>", "<h2>工事の前に確かめておきたいこと</h2>")
    assert _ng(ws) == {"よくある質問", "設計との一致（H2）"}  # FAQ でない H2 は plan に無い H2 になる


def test_faq_question_without_question_mark_or_answer(ws: Path) -> None:
    _html_replace(ws, "<h3>どの地域まで対応していますか？</h3>", "<h3>対応地域について</h3>")
    assert _ng(ws) == {"よくある質問の書式"}


def test_no_strong_fails_density(ws: Path) -> None:
    _edit(ws, lambda a: a.update(html=str(a["html"]).replace("<strong>", "").replace("</strong>", "")))
    assert _ng(ws) == {"強調の密度", "強調の長さ"}


def test_whole_paragraph_strong_fails_length(ws: Path) -> None:
    def fn(a: dict[str, object]) -> None:
        h = str(a["html"]).replace("<strong>", "").replace("</strong>", "")
        a["html"] = h.replace("<p>", "<p><strong>").replace("</p>", "</strong></p>")

    _edit(ws, fn)
    assert "強調の長さ" in _ng(ws)


def test_cta_must_be_in_last_section(ws: Path) -> None:
    _html_replace(
        ws, '<a href="https://www.example.com/">そよかぜ住まい工房のホームページ</a>', "ホームページ"
    )
    _html_replace(
        ws,
        "<h2>浴室リフォームの費用は工事の種類で決まる</h2>",
        '<h2>浴室リフォームの費用は工事の種類で決まる</h2><p><a href="https://www.example.com/">ご相談はこちら</a>'
        "からどうぞ。</p>",
    )
    assert _ng(ws) == {"CTA の位置"}


def test_internal_link_required_when_candidates_exist(ws: Path) -> None:
    _html_replace(
        ws,
        '<a href="https://www.example.com/blog/bath-period/">浴室リフォームの工期についての記事</a>',
        "別の記事",
    )
    # デモの KW は既存記事（工期）の子記事と判定されるので、親記事へのリンクも落ちる
    assert _ng(ws) == {"内部リンクの数", "親記事へのリンク"}


def test_uniqueness_floor(ws: Path) -> None:
    _rules_override(ws, {"uniqueness": {"floor_from_top_pages": False, "min_share": 50.0}})
    r = qc.run(KEY, KW, root=ws)
    assert r["passed"]  # 既定では参考（実在ページで校正できるまで合否に使わない）
    assert next(i for i in r["items"] if i["name"] == "独自性")["status"] == "参考"
    _rules_override(ws, {"uniqueness": {"gate": True, "floor_from_top_pages": False, "min_share": 50.0}})
    assert _ng(ws) == {"独自性"}


def test_company_name_does_not_count_as_unique(ws: Path) -> None:
    from kiji_agent.design import stats

    stuffed, own = stats.unique_share("そよかぜ住まい工房。" * 50, [], frozenset(), {"そよかぜ住まい工房"})
    assert stuffed == 0.0 and not own


def test_too_few_facts_used(ws: Path) -> None:
    _rules_override(ws, {"uniqueness": {"min_facts": 20}})
    assert _ng(ws) == {"使った事実の数"}


def test_original_topic_must_be_written(ws: Path) -> None:
    _plan_edit(
        ws, lambda p: p.update(original_topics=[{"topic": "キッチンの交換", "facts": ["price-kitchen"]}])
    )
    assert _ng(ws) == {"独自の話題"}
    assert (
        any(e["where"].startswith("original_topics") for e in design.check(KEY, KW, root=ws)["errors"])
        is False
    )


def test_missing_plan_fails_original_topics(ws: Path) -> None:
    (_adir(ws) / "plan.yaml").unlink()
    assert _ng(ws) == {"独自の話題", "解決策"}


def test_copy_from_top_page(ws: Path) -> None:
    p1 = (SERP / "p1.html").read_text("utf-8")
    sentence = "一方、タイル張りの在来工法の浴室からユニットバスへ交換する場合は、解体の量が多く"
    assert sentence in p1
    _html_replace(ws, "解説します。</p>", f"解説します。{sentence}なります。</p>", 1)
    assert _ng(ws) == {"上位ページからの転載"}


def _add_sibling(ws: Path, title: str, html: str) -> None:
    sib = company_dir(KEY, ws) / "articles" / "sibling"
    sib.mkdir(parents=True)
    a = json.loads((_adir(ws) / "article.json").read_text("utf-8"))
    a.update(keyword=title, title=title, html=html, slug="sibling")
    (sib / "article.json").write_text(json.dumps(a, ensure_ascii=False), "utf-8")


def test_shared_h2_with_same_company_article(ws: Path) -> None:
    _add_sibling(
        ws,
        "キッチンのリフォームの進め方を詳しく解説",
        "<h2>見積もりに含まれる費用の内訳</h2><p>別の話です。</p><h2>工期とお風呂が使えない期間</h2><p>別の話。</p>",
    )
    assert _ng(ws) == {"同じ会社の記事と同じ見出し"}


def test_child_article_checks(ws: Path) -> None:
    a = json.loads((_adir(ws) / "article.json").read_text("utf-8"))
    _add_sibling(ws, "浴室リフォーム", a["html"])
    design.build_demo(KEY, KW, root=ws)  # 親記事ができたので設計し直す
    d = design.load_design(_adir(ws))
    assert d.relation.verdict == "子記事" and d.relation.parent is not None
    ng = _ng(ws)
    assert {"親記事と同じ見出し", "親記事との本文の近さ", "他の記事との重なり"} <= ng
    errs = [e["where"] for e in design.check(KEY, KW, root=ws)["errors"]]
    assert "sections[].h2" in errs


@pytest.mark.parametrize(
    ("kw", "title", "keyword", "verdict"),
    [
        (
            "浴室リフォーム 費用",
            "浴室リフォームの工期はどれくらい？工事中の過ごし方も解説｜架空工房",
            "",
            "子記事",
        ),
        (
            "浴室リフォーム 費用",
            "浴室リフォームの費用相場と内訳｜工事の種類別に見積もりの見方を解説",
            "",
            "差し替え",
        ),
        ("浴室リフォーム 費用", "キッチンリフォームの費用はどう決まる？見積もりの見方を解説", "", "新規"),
        (
            "浴室リフォーム 補助金",
            "浴室リフォームの費用相場と内訳｜工事の種類別に見積もりの見方を解説",
            "",
            "子記事",
        ),
        ("浴室リフォーム", "浴室リフォームの費用相場と内訳｜工事の種類別に見積もりの見方を解説", "", "新規"),
        ("トイレ交換 費用", "トイレ交換で失敗しない選び方｜タンクありとタンクレスの違い", "", "子記事"),
        ("浴室リフォーム 費用 マンション", "x", "浴室リフォーム 費用", "子記事"),
        ("外壁塗装 色", "浴室リフォームの費用相場と内訳", "", "新規"),
    ],
)
def test_relation_classify_on_realistic_titles(kw: str, title: str, keyword: str, verdict: str) -> None:
    from kiji_agent.design import relation

    p = relation.Parent(url="https://x.example/a/", title=title, keyword=keyword)
    assert relation.classify(kw, [p]).verdict == verdict


def test_demo_kw_is_child_of_existing_period_article(ws: Path) -> None:
    d = design.load_design(_adir(ws))
    assert d.relation.verdict == "子記事"
    assert d.relation.parent is not None and d.relation.parent.url.endswith("/blog/bath-period/")


def test_plan_check_failures(ws: Path) -> None:
    def errs() -> set[str]:
        return {e["where"] for e in design.check(KEY, KW, root=ws)["errors"]}

    assert errs() == set()
    _plan_edit(ws, lambda p: p.update(faq=["相談は無料ですか？"]))
    assert "faq" in errs()
    _plan_edit(ws, lambda p: p.update(faq=["相談は無料です", "a？", "b？"]))
    assert "faq" in errs()
    _plan_edit(ws, lambda p: p.update(faq=["a？", "b？", "c？"], original_topics=[]))
    assert "original_topics" in errs()
    _plan_edit(ws, lambda p: p.update(original_topics=[{"topic": "工期", "facts": ["period-bath"]}]))
    assert "original_topics[0]" in errs()
    _plan_edit(
        ws,
        lambda p: p.update(
            original_topics=[{"topic": "担当制", "facts": ["one-person-in-charge"]}],
            title="お風呂の工事の相場と内訳を工事別に解説します",
        ),
    )
    assert "title" in errs()


def test_intent_detection() -> None:
    from kiji_agent.design import intent

    assert intent.detect("浴室リフォーム 費用") == "cost"
    assert intent.detect("給湯器 寿命") == "maintenance"
    assert intent.detect("ユニットバス とは") == "whatis"
    assert intent.detect("リフォーム") == "general"
    h = intent.hint("浴室リフォーム 費用", "そよかぜ住まい工房")
    assert all("{" not in t for t in h.section_themes + h.faq_seeds + h.title_patterns)


def test_design_records_top_page_measures(ws: Path) -> None:
    d = design.load_design(_adir(ws))
    assert d.top.bands["body_chars"].median > 0
    assert d.top.uniqueness_floor > 0
    assert any(c.fact == "one-person-in-charge" for c in d.original_candidates)
    assert (_adir(ws) / "serp" / "manifest.json").is_file()


def test_body_min_from_top_pages() -> None:
    from kiji_agent.article import rules as wrules
    from kiji_agent.db.models import Rules
    from kiji_agent.design import stats

    w = wrules.defaults()
    w["tags"]["always_forbidden"] = []
    band = stats.Band(low=5200.0, high=13000.0, median=9000.0)
    top = design.TopPages(
        bands={k: band for k in stats.MEASURES},
        coverage_high=None,
        coverage_mid=None,
        attainment=0.0,
        uniqueness_floor=9.2,
        shares={},
        heading_words=[],
        title_words=[],
        common_prices=[],
    )
    tuned, _ = design.tune_writing(w, Rules(), Path("/nonexistent"), top)
    assert tuned["body"]["min_chars"] == 5200 and tuned["uniqueness"]["min_share"] == 9.2
    fixed, _ = design.tune_writing(
        w, Rules.model_validate({"writing": {"min_chars": 3000}}), Path("/nonexistent"), top
    )
    assert fixed["body"]["min_chars"] == 3000


def test_text_helpers() -> None:
    assert qtext.unbalanced_tags("<p>a</p><p>b") == ["p（開始 2・終了 1）"]
    assert qtext.unbalanced_tags('<p class="x">a</p><a href="/">b</a>') == []
    faq = qtext.faq_blocks(
        "<h2>よくあるご質問</h2><h3>Q1？</h3><p>A1</p><h3>Q2？</h3><h2>次</h2>", "よくある"
    )
    assert faq == [("Q1？", "A1"), ("Q2？", "")]
    assert qtext.faq_blocks("<h2>ほか</h2>", "よくある") is None
    found = qtext.prose_defects("費用をを確認します。「かっこ。")
    assert any("助詞" in f for f in found) and any("括弧" in f for f in found)


def test_identical_paragraph_in_another_article(ws: Path) -> None:
    a = json.loads((_adir(ws) / "article.json").read_text("utf-8"))
    para = next(p for p in qtext.soup(a["html"]).find_all("p") if len(p.get_text()) >= 60)
    other = ws / "companies" / "other-co" / "articles" / "x"
    other.mkdir(parents=True)
    a.update(title="別の会社の別の記事のタイトルです。重なりません", html=f"<h2>別</h2>{para}")
    (other / "article.json").write_text(json.dumps(a, ensure_ascii=False), "utf-8")
    assert _ng(ws) == {"他の記事と同じ段落"}


def test_other_workspace_company_name(ws: Path) -> None:
    d = ws / "companies" / "rival-co"
    d.mkdir(parents=True)
    (d / "company.yaml").write_text("name: ライバル住設工業\n", "utf-8")
    _append(ws, "<p>ライバル住設工業の施工例と見比べる方もいらっしゃいます。</p>")
    assert _ng(ws) == {"他社名（workspace の他の企業）"}


def test_required_terms_are_reference(ws: Path) -> None:
    rp = company_dir(KEY, ws) / "rules.yaml"
    rules = yaml.safe_load(rp.read_text("utf-8"))
    rules["required_terms"] = ["担当制", "ショールーム"]
    rp.write_text(yaml.safe_dump(rules, allow_unicode=True), "utf-8")
    r = qc.run(KEY, KW, root=ws)
    assert r["passed"]
    item = next(i for i in r["items"] if i["name"] == "必ず入れる語")
    assert item["status"] == "参考" and item["evidence"] == ["ショールーム"]


def test_contact_and_area_facts_are_not_original_candidates(ws: Path) -> None:
    d = design.load_design(_adir(ws))
    facts = {c.fact for c in d.original_candidates}
    assert not facts & {"hours", "area"}


def test_paragraph_defects() -> None:
    found = qtext.paragraph_defects(
        "<p>はじめに説明します。</p><p>を確認してください。</p><p>文で終わらない段落がここにあり、句点が最後まで出てきません</p>"
    )
    assert any("助詞で始まる" in f for f in found) and any("文で終わらない" in f for f in found)
    assert any("簡体字" in f for f in qtext.prose_defects("这个说明です。"))


# ── 独自のネタと解決策（originals.yaml・plan.yaml の solution） ─────────────

SOL_H2 = "<h2>追加工事で予算が崩れないための当社の進め方</h2>"
CASE_SENT = "工期は7日、費用は152万円（税込）で、冬でも浴室に入るときの寒さが和らいだとうかがっています。"
VOICE = "「見積もりの項目を一つずつ説明してもらえたので、他社と比べやすかった」"


def _originals_edit(ws: Path, fn: Callable[[dict[str, Any]], None]) -> None:
    p = company_dir(KEY, ws) / "originals.yaml"
    data = yaml.safe_load(p.read_text("utf-8"))
    fn(data)
    p.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), "utf-8")


def test_design_lists_originals_by_relevance(ws: Path) -> None:
    d = design.load_design(_adir(ws))
    ids = [o.id for o in d.originals]
    assert ids[0] == "case-aoba-conventional"
    assert all(o.usable for o in d.originals)
    assert {o.id for o in d.originals if o.experience} == {
        "case-aoba-conventional",
        "voice-minato-estimate",
        "opinion-grade",
        "method-underfloor-check",
    }
    assert "独自のネタ（originals.yaml" in (_adir(ws) / "design.md").read_text("utf-8")


def test_unrelated_original_is_not_usable(ws: Path) -> None:
    def add(o: dict[str, Any]) -> None:
        items = o["items"]
        assert isinstance(items, list)
        items.append(
            {
                "id": "case-garden",
                "kind": "case",
                "title": "庭の植木の剪定",
                "topics": ["植木", "剪定"],
                "situation": "庭木が伸びて隣家にかかっていた。",
                "action": "3本を剪定した。",
                "result": "2時間で終わった。",
                "consent": True,
                "source": "company",
            }
        )

    _originals_edit(ws, add)
    design.build_demo(KEY, KW, root=ws)
    by = {o.id: o for o in design.load_design(_adir(ws)).originals}
    assert by["case-garden"].usable is False
    _plan_edit(ws, lambda p: p["solution"].update(originals=["case-garden"]))
    where = {e["where"] for e in design.check(KEY, KW, root=ws)["errors"]}
    assert "solution.originals" in where


def test_design_without_originals_stops(ws: Path) -> None:
    (company_dir(KEY, ws) / "originals.yaml").unlink()
    design.build_demo(KEY, KW, root=ws)
    d = design.load_design(_adir(ws))
    assert d.originals == [] and "kiji db interview" in d.originals_note
    errs = design.check(KEY, KW, root=ws)["errors"]
    assert any(e["where"] == "originals" for e in errs)


def test_unapproved_originals_are_not_used(ws: Path) -> None:
    _originals_edit(ws, lambda o: o.update(approved=False))
    design.build_demo(KEY, KW, root=ws)
    assert design.load_design(_adir(ws)).originals == []
    assert "独自のネタ" in _ng(ws)


def test_plan_solution_checks(ws: Path) -> None:
    def errs() -> set[str]:
        return {e["where"] for e in design.check(KEY, KW, root=ws)["errors"]}

    _plan_edit(ws, lambda p: p.pop("solution"))
    assert "solution" in errs()
    _plan_edit(
        ws,
        lambda p: p.update(
            solution={
                "problem": "費用が不安",
                "answer": "費用は工事の種類で決まります。見積もりは内訳で比べます。",
                "h2": "存在しない見出し",
                "originals": ["data-conventional-share"],
            }
        ),
    )
    e = errs()
    assert {"solution.h2", "solution.originals"} <= e  # 見出しが無い・経験の種類が無い
    _plan_edit(ws, lambda p: p["solution"].update(originals=["no-such"]))
    assert "solution.originals" in errs()


def test_plan_needs_enough_originals(ws: Path) -> None:
    def fn(p: dict[str, Any]) -> None:
        p["solution"]["originals"] = ["case-aoba-conventional"]
        p["original_topics"] = [{"topic": "担当制", "facts": ["one-person-in-charge", "staff"]}]

    _plan_edit(ws, fn)
    errs = design.check(KEY, KW, root=ws)["errors"]
    assert any(e["where"] == "originals" and "1 件" in e["message"] for e in errs)


def test_values_only_sentence_is_not_written(ws: Path) -> None:
    # 事例の文章を値だけの文に置き換える：値はすべて本文にあるが、話は書かれていない
    def fn(a: dict[str, Any]) -> None:
        h = str(a["html"])
        start = h.index("<h3>事例：あおば町・築35年の在来工法の浴室</h3>")
        end = h.index("<h3>内訳を一つずつ説明する見積もり</h3>")
        a["html"] = h[:start] + "<h3>事例</h3><p>築35年、7日、152万円が目安です。</p>" + h[end:]

    _edit(ws, fn)
    ng = _ng(ws)
    assert {"独自のネタの反映", "解決策の独自のネタ"} <= ng


def test_voice_must_be_quoted_verbatim(ws: Path) -> None:
    _html_replace(ws, VOICE, "「説明が分かりやすかった」")
    ng = _ng(ws)
    assert "独自のネタの反映" in ng and "解決策の独自のネタ" in ng


def test_solution_heading_missing(ws: Path) -> None:
    _html_replace(ws, SOL_H2, "<h2>予算の守り方</h2>")
    assert "解決策の見出し" in _ng(ws)


def test_solution_without_evidence(ws: Path) -> None:
    # 解決策の根拠に値の無いネタだけを置き、数字も引用も無い解決策にする
    _plan_edit(ws, lambda p: p["solution"].update(originals=["method-underfloor-check"]))

    def drop_values(o: dict[str, Any]) -> None:
        for it in o["items"]:
            if it["id"] == "method-underfloor-check":
                it["values"] = []

    _originals_edit(ws, drop_values)
    assert "解決策の根拠の形" in _ng(ws)


def test_fabricated_quote_fails(ws: Path) -> None:
    _html_replace(
        ws,
        "工事のあとまで安心できる</h2>\n",
        "工事のあとまで安心できる</h2>\n<p>お客様からは「本当に丁寧な工事で、家族みんなが大満足しています」という声もいただいています。</p>\n",
        1,
    )
    assert "引用の出どころ" in _ng(ws)


def test_answer_in_lead_is_reference_by_default(ws: Path) -> None:
    _plan_edit(ws, lambda p: p["solution"].update(answer="保証書の再発行には三週間の審査期間を要します。"))
    r = qc.run(KEY, KW, root=ws)
    item = next(i for i in r["items"] if i["name"] == "結論の先出し")
    assert item["status"] == "参考"
    _rules_override(ws, {"solution": {"answer_in_lead_gate": True}})
    assert "結論の先出し" in _ng(ws)


def test_too_few_original_sentences(ws: Path) -> None:
    _rules_override(ws, {"original": {"sentence_share": 0.5}})
    assert "独自のネタの文の割合" in _ng(ws)


def test_unknown_originals_used_id(ws: Path) -> None:
    _edit(ws, lambda a: a.update(originals_used=[*a["originals_used"], "no-such"]))
    assert "使った独自のネタの id" in _ng(ws)


def test_original_numbers_are_sourced(ws: Path) -> None:
    # 事例の金額は使った独自のネタにあるので「出典の無い数字」にならない。外すと出典の無い数字になる
    _edit(
        ws,
        lambda a: a.update(originals_used=[i for i in a["originals_used"] if i != "case-aoba-conventional"]),
    )
    assert "出典の無い数字" in _ng(ws)


def test_has_value_respects_digit_boundaries() -> None:
    assert qtext.has_value("工期は7日です", "7日")
    assert not qtext.has_value("工期は17日です", "7日")
    assert not qtext.has_value("1520万円", "152万円")
    assert qtext.has_value("費用は１５２万円", "152万円")
    assert qtext.h2_section("<h2>A</h2><p>x</p><h2>B</h2><p>y</p>", "B") == "y"
    assert qtext.h2_section("<h2>A</h2><p>x</p>", "C") is None
    assert qtext.quotes("「短い」と「これは十五文字以上ある長い引用の言葉です」", 15) == [
        "これは十五文字以上ある長い引用の言葉です"
    ]


def test_service_cores() -> None:
    assert design.service_cores(["浴室リフォーム", "キッチンリフォーム", "トイレ交換", "洗面台交換"]) == [
        "浴室",
        "キッチン",
        "トイレ",
        "洗面台",
    ]
    assert design.service_cores(["外壁塗装"]) == ["外壁塗装"]


def test_other_service_story_is_not_usable(ws: Path) -> None:
    def add(o: dict[str, Any]) -> None:
        o["items"].append(
            {
                "id": "case-kitchen",
                "kind": "case",
                "title": "築20年のキッチンリフォーム",
                "topics": ["キッチンリフォーム", "費用", "見積もり", "工期"],
                "situation": "築20年の住宅で、キッチンの収納が足りなかった。",
                "action": "壁付けのシステムキッチンに交換した。",
                "result": "工期は3日だった。",
                "consent": True,
                "source": "company",
            }
        )

    _originals_edit(ws, add)
    design.build_demo(KEY, KW, root=ws)
    by = {o.id: o for o in design.load_design(_adir(ws)).originals}
    assert by["case-kitchen"].usable is False and by["case-kitchen"].off_subject is True
    assert by["method-underfloor-check"].usable is True  # 主題の語が無くても、費用の話題と重なる


def test_paraphrased_case_is_still_written(ws: Path) -> None:
    def fn(a: dict[str, Any]) -> None:
        h = str(a["html"])
        start = h.index("<h3>事例：あおば町・築35年の在来工法の浴室</h3>")
        end = h.index("<h3>内訳を一つずつ説明する見積もり</h3>")
        a["html"] = (
            h[:start] + "<h3>事例：あおば町で築35年のお風呂を替えたケース</h3>"
            "<p>あおば町にある築35年の木の家では、タイルのお風呂が冬場ひどく冷え込み、床の継ぎ目にもひびが"
            "入っていました。古い浴室を壊してみると、土台が一部くさっていたので、まず直してから、床に断熱の層が"
            "あるユニットバスに入れ替えました。かかった日数は7日、金額は152万円（税込）です。工事のあとは、冬に"
            "お風呂へ入るときのひやっとした感じが軽くなったと聞いています。</p>" + h[end:]
        )

    _edit(ws, fn)
    ng = _ng(ws)
    assert "独自のネタの反映" not in ng and "解決策の独自のネタ" not in ng, ng


def test_reusing_original_paragraph_in_another_article_fails(ws: Path) -> None:
    a = json.loads((_adir(ws) / "article.json").read_text("utf-8"))
    h = a["html"]
    case = h[h.index("<h3>事例：あおば町") : h.index("<h3>内訳を一つずつ説明する見積もり</h3>")]
    sib = design.article_dir(KEY, "浴室 寒さ 対策", ws)
    sib.mkdir(parents=True, exist_ok=True)
    sib_article = {
        "keyword": "浴室 寒さ 対策",
        "title": "浴室の寒さ対策",
        "slug": "bath-cold",
        "meta_description": "冬の浴室の寒さ対策を紹介します。",
        "html": "<h2>寒さ対策の事例</h2>" + case,
        "facts_used": [],
        "originals_used": ["case-aoba-conventional"],
        "claims": [],
    }
    (sib / "article.json").write_text(json.dumps(sib_article, ensure_ascii=False), "utf-8")
    assert "他の記事と同じ段落" in _ng(ws)


# ── 著者・監修者（誰が書いたか） ─────────────────────


def test_author_required_in_plan_and_body(ws: Path) -> None:
    _plan_edit(ws, lambda p: p.pop("author"))
    assert any(e["where"] == "author" for e in design.check(KEY, KW, root=ws)["errors"])
    _plan_edit(ws, lambda p: p.update(author="nobody"))
    assert any("nobody" in e["message"] for e in design.check(KEY, KW, root=ws)["errors"])
    _edit(ws, lambda a: a.update(author=""))
    assert "著者の表示" in _ng(ws)


def test_author_name_and_role_must_be_in_body(ws: Path) -> None:
    _html_replace(ws, "山本 太一（一級建築士）", "当社の担当者")
    assert "著者の表示" in _ng(ws)


def test_unknown_supervisor(ws: Path) -> None:
    _edit(ws, lambda a: a.update(supervisor="no-such"))
    assert "監修者の表示" in _ng(ws)


def test_author_can_be_turned_off(ws: Path) -> None:
    _edit(ws, lambda a: a.update(author=""))
    _rules_override(ws, {"author": {"required": False}})
    assert "著者の表示" not in _ng(ws)


def test_data_original_needs_scope_in_body(ws: Path) -> None:
    _html_replace(ws, "2025年1月〜12月に完了した浴室リフォームを当社で数えたところ、", "当社では、")
    ng = _ng(ws)
    assert "自社データの集計の範囲" in ng


def test_scope_numbers() -> None:
    assert qtext.scope_numbers("2025年1月〜12月に完了した42件") == ["2025年", "1月", "12月", "42件"]


# ── 出典の明示 ─────────────────────────────


def test_claim_needs_source_name_next_to_number(ws: Path) -> None:
    def add(a: dict[str, Any]) -> None:
        a["html"] = (
            str(a["html"]) + "<p>調べた範囲では、平均は98万円ほどでした。</p><p>住まいの調査会による。</p>"
        )
        a["claims"] = [
            {
                "text": "98万円",
                "source": "https://stat.example.jp/bath-survey/",
                "source_name": "住まいの調査会",
            }
        ]

    _edit(ws, add)  # 出典の名前が数字と別の段落にある
    assert _ng(ws) == {"出典の明示"}
    _edit(ws, lambda a: a["claims"][0].update(source_name=""))
    assert "出典の明示" in _ng(ws)


# ── 情報の新しさ ─────────────────────────────


def test_old_source_fails_freshness(ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KIJI_TODAY", "2028-01-15")
    r = qc.run(KEY, KW, root=ws)
    item = next(i for i in r["items"] if i["name"] == "出典の確認日")
    assert item["status"] == "NG" and any("price" in e for e in item["evidence"])
    _rules_override(ws, {"freshness": {"max_age_days": 800}})
    assert "出典の確認日" not in _ng(ws)


def test_kiji_today_must_be_a_date(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiji_agent.paths import today

    monkeypatch.setenv("KIJI_TODAY", "2026/12/30")
    with pytest.raises(ValueError, match="KIJI_TODAY"):
        today()


# ── 通し運転で見つかった点 ─────────────────────────


def test_one_page_per_site(ws: Path, tmp_path: Path) -> None:
    src = SERP
    dst = tmp_path / "serp"
    shutil.copytree(src, dst)
    m = json.loads((dst / "manifest.json").read_text("utf-8"))
    m["pages"][1]["url"] = "https://www.example.net/other/"  # 1位と同じサイトにする
    (dst / "manifest.json").write_text(json.dumps(m, ensure_ascii=False), "utf-8")
    design.build(KEY, KW, from_dir=dst, root=ws)
    d = design.load_design(_adir(ws))
    assert any("同じサイト" in p.skip_reason for p in d.pages)


def test_plan_h2_must_match_article(ws: Path) -> None:
    _html_replace(ws, "<h2>工期とお風呂が使えない期間</h2>", "<h2>工期の目安</h2>")
    assert "設計との一致（H2）" in _ng(ws)


def test_common_prices_list_their_pages() -> None:
    from kiji_agent.design import stats

    texts = ["相場は100万円です", "100万円ほど", "目安は100万円", "50万円"]
    rows = stats.common_prices(texts, urls=["u1", "u2", "u3", "u4"])
    assert rows == [
        {"price": "100万円", "pages": 3, "urls": ["u1", "u2", "u3"], "context": "相場は100万円です"}
    ]


def test_article_rules_with_keyword_returns_tuned_values(ws: Path) -> None:
    plain = article.rules(KEY, root=ws)
    tuned = article.rules(KEY, KW, root=ws)
    assert tuned["strong"]["per_1000_min"] < plain["strong"]["per_1000_min"]  # 自社の文体に合わせて下がる
    assert tuned == design.load_design(_adir(ws)).writing


def test_market_price_with_top_page_claim_passes(ws: Path, tmp_path: Path) -> None:
    # 上位ページ（1位）に金額を書き足した保存 HTML で設計し直し、その金額を出典つきで使う
    dst = tmp_path / "serp"
    shutil.copytree(SERP, dst)
    p1 = dst / "p1.html"
    p1.write_text(
        p1.read_text("utf-8").replace("</main>", "<p>在来工法からの交換は120万円ほどです。</p></main>"),
        "utf-8",
    )
    design.build(KEY, KW, from_dir=dst, root=ws)
    url = "https://www.example.net/bath/cost/"

    def add(a: dict[str, Any]) -> None:
        a["html"] = str(a["html"]).replace(
            "<h2>見積もりに含まれる費用の内訳</h2>",
            "<p>解説サイトの例では、在来工法からの交換は120万円ほどと紹介されています。</p>"
            "<h2>見積もりに含まれる費用の内訳</h2>",
        )
        a["claims"] = [{"text": "120万円", "source": url, "source_name": "解説サイトの例"}]

    _edit(ws, add)
    ng = _ng(ws)
    assert "出典の無い数字" not in ng and "出典ページとの照合" not in ng and "出典の明示" not in ng, ng


def test_top_pages_drop_related_blocks_and_read_site_name(ws: Path, tmp_path: Path) -> None:
    dst = tmp_path / "serp"
    shutil.copytree(SERP, dst)
    p1 = dst / "p1.html"
    html = p1.read_text("utf-8").replace(
        "</main>",
        '<div class="related-posts"><h2>ニッチとは？おしゃれな使い方</h2><p>関連記事です。</p></div></main>',
    )
    html = html.replace("<head>", '<head><meta property="og:site_name" content="リフォームの手引き">', 1)
    p1.write_text(html, "utf-8")
    design.build(KEY, KW, from_dir=dst, root=ws)
    page = design.load_design(_adir(ws)).pages[0]
    assert page.site_name == "リフォームの手引き"
    assert not any("ニッチ" in h for h in page.headings)


def test_plan_may_list_the_faq_heading(ws: Path) -> None:
    adir = _adir(ws)
    plan = yaml.safe_load((adir / "plan.yaml").read_text("utf-8"))
    plan["sections"].append({"h2": "よくあるご質問", "h3": [], "points": ["工期", "保証"]})
    (adir / "plan.yaml").write_text(yaml.safe_dump(plan, allow_unicode=True, sort_keys=False), "utf-8")
    assert "設計との一致（H2）" not in _ng(ws)


def test_drop_related_keeps_page_when_body_class_matches() -> None:
    from kiji_agent.db.extract import main_content, text_of

    body = "<p>" + "浴室の交換は工期と費用を先に確かめます。" * 30 + "</p>"
    html = f'<html><body class="sns has-sidebar"><div class="content">{body}</div>' + (
        '<div class="box_ranking"><p>人気の記事ランキング</p></div></body></html>'
    )
    text = text_of(main_content(html, drop_related=True)[1])
    assert "浴室の交換" in text and "ランキング" not in text


def test_build_warns_when_usable_originals_are_short(ws: Path) -> None:
    _rules_override(ws, {"original": {"min_items": 9}})
    result = design.build_demo(KEY, KW, root=ws)
    assert "使える独自のネタが" in result["originals_note"]
    md = (_adir(ws) / "design.md").read_text("utf-8")
    assert "> **注意：**" in md and "使う独自のネタ 9 件以上" in md


def test_price_context_prefers_explanatory_sentence() -> None:
    from kiji_agent.design import stats

    text = (
        "トイレ交換の費用相場\n目次\n2〜30万円の内訳\n本体と工事を合わせた費用は、2〜30万円ほどが目安です。\n"
    )
    assert stats._price_context(text, "30万円") == "本体と工事を合わせた費用は、2〜30万円ほどが目安です。"


def test_top_medians_are_rounded(ws: Path) -> None:
    t = design.load_design(_adir(ws)).top
    for v in (t.attainment, t.coverage_high, t.coverage_mid):
        assert v is None or v == round(v, 1)
