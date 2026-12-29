"""工程1（企業 DB）のテスト。ネットワークも認証情報も使わない。"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from click.testing import CliRunner
from pydantic import ValidationError

from kiji_agent.cli import main
from kiji_agent.db import extract, fetch, rag, service
from kiji_agent.db.models import Company, Fact, Source
from kiji_agent.paths import InvalidKeyError, company_dir, repo_root, validate_key


def _company(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "key": "acme",
        "name": "架空商店",
        "industry": "小売",
        "sources": [
            {"id": "top", "kind": "url", "ref": "https://www.example.com/", "checked_at": "2026-12-01"}
        ],
        "facts": [
            {
                "id": "f1",
                "category": "profile",
                "statement": "2001年に創業しました。",
                "values": ["2001年"],
                "source": "top",
            }
        ],
    }
    base.update(over)
    return base


# ── スキーマ ───────────────────────────────


def test_company_model_accepts_minimal() -> None:
    c = Company.model_validate(_company())
    assert c.facts[0].values == ["2001年"]


def test_fact_without_source_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Fact.model_validate({"id": "f1", "category": "profile", "statement": "2001年に創業しました。"})


def test_fact_pointing_to_unknown_source_is_rejected() -> None:
    data = _company()
    data["facts"][0]["source"] = "nowhere"
    with pytest.raises(ValidationError, match="sources に無い"):
        Company.model_validate(data)


def test_fact_value_must_appear_in_statement() -> None:
    data = _company()
    data["facts"][0]["values"] = ["1999年"]
    with pytest.raises(ValidationError, match="含まれていない"):
        Company.model_validate(data)


@pytest.mark.parametrize("ref", ["/etc/passwd", "../secret.pdf", "a/../../b.pdf"])
def test_document_source_must_stay_under_docs(ref: str) -> None:
    with pytest.raises(ValidationError):
        Source.model_validate({"id": "d", "kind": "document", "ref": ref, "checked_at": "2026-12-01"})


def test_url_source_needs_http_scheme() -> None:
    with pytest.raises(ValidationError):
        Source.model_validate({"id": "u", "kind": "url", "ref": "ftp://x", "checked_at": "2026-12-01"})


def test_unknown_field_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Company.model_validate(_company(extra_field=1))


@pytest.mark.parametrize("key", ["", "Acme", "a/b", "../x", "-x", "a" * 65, "日本"])
def test_invalid_keys(key: str) -> None:
    with pytest.raises(InvalidKeyError):
        validate_key(key)


def test_schemas_are_in_sync(tmp_path: Path) -> None:
    service.export_schemas(tmp_path)
    shipped = repo_root() / "schemas"
    for name in service.SCHEMA_MODELS:
        assert (tmp_path / name).read_text("utf-8") == (shipped / name).read_text("utf-8"), (
            f"schemas/{name} が古い。`kiji db schema` で作り直す"
        )


# ── デモ企業で通しで ─────────────────────────


@pytest.fixture
def demo_root(tmp_path: Path) -> Path:
    service.init_demo(root=tmp_path)
    return tmp_path


def test_demo_validates(demo_root: Path) -> None:
    result = service.validate(service.DEMO_KEY, root=demo_root)
    assert result == {"ok": True, "errors": [], "warnings": []}


def test_demo_build_produces_three_layers(demo_root: Path) -> None:
    result = service.build(service.DEMO_KEY, root=demo_root)
    assert result["articles"] == 3
    assert result["style"]["desu_masu_ratio"] >= 0.6
    d = company_dir(service.DEMO_KEY, demo_root)
    style = rag.StyleProfile.model_validate_json((d / "style_profile.json").read_text("utf-8"))
    assert style.avg_h2 >= 4
    knowledge = rag.Knowledge.model_validate_json((d / "knowledge.json").read_text("utf-8"))
    cands = [c for ch in knowledge.chunks for c in ch.candidates]
    assert any("最長10年" in c for c in cands)
    assert all(ch.url.startswith("https://www.example.com/") for ch in knowledge.chunks)


def test_demo_search_finds_bath_period(demo_root: Path) -> None:
    service.build(service.DEMO_KEY, root=demo_root)
    d = company_dir(service.DEMO_KEY, demo_root)
    index = rag.ArticleIndex.model_validate_json((d / "article_index.json").read_text("utf-8"))
    hits = rag.search(index, "浴室リフォーム 工期", top_k=1)
    assert hits
    assert "bath-period" in hits[0][0].url


def test_demo_hints_find_company_table(demo_root: Path) -> None:
    pages = {p["url"]: p for p in service.hints(service.DEMO_KEY, root=demo_root)["pages"]}
    comp = pages["https://www.example.com/company/"]
    assert comp["pairs"]["創業"] == "2008年4月"
    assert comp["values"]["license"] == ["架空県知事許可（般-20）第00000号"]
    assert "78万円〜135万円" in pages["https://www.example.com/price/"]["values"]["price"]


def _write_company(root: Path, data: dict[str, Any]) -> Path:
    d = company_dir(data["key"], root)
    d.mkdir(parents=True)
    (d / "company.yaml").write_text(yaml.safe_dump(data, allow_unicode=True), "utf-8")
    (d / "rules.yaml").write_text("schema_version: 1\n", "utf-8")
    return d


def test_validate_reports_missing_document_and_future_date(tmp_path: Path) -> None:
    future = (date.today() + timedelta(days=3)).isoformat()
    data = _company(
        sources=[
            {"id": "top", "kind": "url", "ref": "https://www.example.com/", "checked_at": future},
            {"id": "doc", "kind": "document", "ref": "brochure.pdf", "checked_at": "2026-12-01"},
        ]
    )
    _write_company(tmp_path, data)
    result = service.validate("acme", root=tmp_path)
    assert not result["ok"]
    messages = " ".join(e["message"] for e in result["errors"])
    assert "未来" in messages
    assert "docs/brochure.pdf" in messages
    assert any("読み取り済み" in w["message"] for w in result["warnings"])


def test_validate_reports_schema_errors_with_location(tmp_path: Path) -> None:
    data = _company()
    data["facts"][0].pop("source")
    _write_company(tmp_path, data)
    result = service.validate("acme", root=tmp_path)
    assert not result["ok"]
    assert any(e["where"].startswith("facts.0") for e in result["errors"])


def test_init_does_not_overwrite(tmp_path: Path) -> None:
    first = service.init_company("acme", "架空商店", root=tmp_path)
    assert first["created"] == ["company.yaml", "rules.yaml"]
    assert service.init_company("acme", root=tmp_path)["created"] == []


def test_cli_validate_exit_code(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KIJI_WORKSPACE", str(tmp_path))
    runner = CliRunner()
    assert runner.invoke(main, ["db", "init-demo"]).exit_code == 0
    ok = runner.invoke(main, ["db", "validate", service.DEMO_KEY])
    assert ok.exit_code == 0, ok.output
    bad = runner.invoke(main, ["db", "validate", "no-such-company"])
    assert bad.exit_code == 1
    assert json.loads(bad.output)["ok"] is False
    invalid = runner.invoke(main, ["db", "init", "../evil"])
    assert invalid.exit_code == 1


# ── 抽出 ──────────────────────────────────


def test_flatten_recovers_nested_sections() -> None:
    html = "<div><section><div><h2>保証</h2></div><div><p>最長10年の保証です。</p></div></section></div>"
    assert extract.sections(html) == []
    assert extract.sections(extract.flatten_by_headings(html)) == [("保証", "最長10年の保証です。")]


def test_fact_candidates_skip_questions_and_fragments() -> None:
    text = "\n".join(
        [
            "見積もりは無料ですか？",
            "■料金 ・A・B・C",
            "施工部分には最長10年の保証を付けています。",
            "丁寧に対応します。",
        ]
    )
    assert rag.fact_candidates(text) == ["施工部分には最長10年の保証を付けています。"]


# ── 公開サイトの読み取り（ネットワークはモック） ───────────


def _site(request: httpx.Request) -> httpx.Response:
    html = "text/html; charset=utf-8"
    routes: dict[str, tuple[str, str]] = {
        "/robots.txt": ("text/plain", "User-agent: *\nDisallow: /private/\n"),
        "/sitemap.xml": (
            "application/xml",
            "<urlset><url><loc>https://www.example.com/company/</loc></url>"
            "<url><loc>https://www.example.com/private/secret/</loc></url>"
            "<url><loc>https://other.example.org/x/</loc></url></urlset>",
        ),
        "/": (
            html,
            '<html><title>top</title><body><a href="/faq/">faq</a>'
            '<a href="https://other.example.org/">x</a></body></html>',
        ),
        "/company/": (html, "<html><title>会社概要</title><body><p>創業2001年</p></body></html>"),
        "/faq/": (html, "<html><title>FAQ</title><body><p>Q</p></body></html>"),
    }
    if request.url.host != "www.example.com" or request.url.path not in routes:
        return httpx.Response(404)
    ctype, body = routes[request.url.path]
    return httpx.Response(200, headers={"content-type": ctype}, text=body)


def test_fetch_site_respects_robots_and_host(tmp_path: Path) -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        assert request.headers["user-agent"].startswith("kiji-agent/")
        return _site(request)

    sleeps: list[float] = []
    client = httpx.Client(transport=httpx.MockTransport(handler), headers={"User-Agent": fetch.USER_AGENT})
    manifest, _ = fetch.fetch_site(
        tmp_path, "https://www.example.com", delay=1.5, client=client, sleep=sleeps.append
    )
    urls = {p.url for p in manifest.pages}
    assert urls == {
        "https://www.example.com/",
        "https://www.example.com/company/",
        "https://www.example.com/faq/",
    }
    assert not any("/private/" in u or "other.example.org" in u for u in seen)
    assert sleeps and all(s == 1.5 for s in sleeps)


def test_fetch_from_dir_rejects_path_escape(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (tmp_path / "outside.html").write_text("<html></html>", "utf-8")
    (src / "manifest.json").write_text(
        json.dumps([{"url": "https://www.example.com/", "file": "../outside.html"}])
    )
    with pytest.raises(ValueError, match="外を指して"):
        fetch.fetch_from_dir(tmp_path / "company", src)


def test_validate_warns_about_sources_outside_own_site(tmp_path: Path) -> None:
    data = _company(
        site_url="https://www.example.com/",
        sources=[
            {"id": "top", "kind": "url", "ref": "https://www.example.com/", "checked_at": "2026-12-01"},
            {
                "id": "other",
                "kind": "url",
                "ref": "https://other-company.example/",
                "checked_at": "2026-12-01",
            },
        ],
    )
    _write_company(tmp_path, data)
    result = service.validate("acme", root=tmp_path)
    assert any(w["where"] == "sources.other" and "外のページ" in w["message"] for w in result["warnings"])
    assert not any(w["where"] == "sources.top" and "外のページ" in w["message"] for w in result["warnings"])


# ── 独自のネタ（originals.yaml） ─────────────────────────


def _orig_ws(tmp_path: Path) -> Path:
    service.init_demo(root=tmp_path)
    return company_dir(service.DEMO_KEY, tmp_path)


def _orig_edit(d: Path, fn: Any) -> None:
    p = d / "originals.yaml"
    data = yaml.safe_load(p.read_text("utf-8"))
    fn(data)
    p.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), "utf-8")


def _item(data: dict[str, Any], oid: str) -> dict[str, Any]:
    found: dict[str, Any] = next(i for i in data["items"] if i["id"] == oid)
    return found


def test_demo_originals_validate(tmp_path: Path) -> None:
    _orig_ws(tmp_path)
    r = service.validate(service.DEMO_KEY, root=tmp_path)
    assert r["ok"] and r["warnings"] == [], r


@pytest.mark.parametrize(
    ("oid", "change", "needle"),
    [
        ("case-aoba-conventional", {"result": ""}, "result"),
        ("voice-minato-estimate", {"consent": False}, "consent"),
        ("opinion-grade", {"values": ["20年"]}, "20年"),
    ],
)
def test_original_item_shape_errors(tmp_path: Path, oid: str, change: dict[str, Any], needle: str) -> None:
    d = _orig_ws(tmp_path)
    _orig_edit(d, lambda o: _item(o, oid).update(change))
    r = service.validate(service.DEMO_KEY, root=tmp_path)
    assert not r["ok"] and any(needle in e["message"] for e in r["errors"]), r


def test_original_must_be_in_interview_document(tmp_path: Path) -> None:
    d = _orig_ws(tmp_path)

    def fn(o: dict[str, Any]) -> None:
        it = _item(o, "case-aoba-conventional")
        it["result"] = it["result"].replace("152万円", "98万円")
        it["values"] = ["築35年", "7日", "98万円"]

    _orig_edit(d, fn)
    r = service.validate(service.DEMO_KEY, root=tmp_path)
    assert any("98万円" in e["message"] and "docs/interview.md" in e["message"] for e in r["errors"]), r


def test_original_unknown_source(tmp_path: Path) -> None:
    d = _orig_ws(tmp_path)
    _orig_edit(d, lambda o: _item(o, "opinion-grade").update(source="nowhere"))
    r = service.validate(service.DEMO_KEY, root=tmp_path)
    assert any("nowhere" in e["message"] for e in r["errors"])


def test_original_warnings(tmp_path: Path) -> None:
    d = _orig_ws(tmp_path)

    def fn(o: dict[str, Any]) -> None:
        o["approved"] = False
        _item(o, "case-aoba-conventional")["consent"] = False
        o["items"].append(
            {
                "id": "method-vague",
                "kind": "method",
                "title": "丁寧な対応",
                "claim": "丁寧で安心の対応を心がけています。",
                "reason": "お客様第一だからです。",
                "source": "company",
            }
        )

    _orig_edit(d, fn)
    r = service.validate(service.DEMO_KEY, root=tmp_path)
    msgs = " ".join(w["message"] for w in r["warnings"])
    assert r["ok"]
    assert "承認" in msgs and "掲載の同意" in msgs and "具体性" in msgs and "決まり文句" in msgs


def test_missing_originals_is_a_warning(tmp_path: Path) -> None:
    d = _orig_ws(tmp_path)
    (d / "originals.yaml").unlink()
    r = service.validate(service.DEMO_KEY, root=tmp_path)
    assert r["ok"] and any("kiji db interview" in w["message"] for w in r["warnings"])


def test_interview_sheet(tmp_path: Path) -> None:
    service.init_company("acme", name="テスト工務店", root=tmp_path)
    r = service.interview("acme", root=tmp_path)
    p = Path(r["path"])
    assert r["created"] and "テスト工務店" in p.read_text("utf-8") and "掲載の同意" in p.read_text("utf-8")
    p.write_text("答え", "utf-8")
    assert service.interview("acme", root=tmp_path)["created"] is False
    assert p.read_text("utf-8") == "答え"


def test_person_must_be_in_interview_document(tmp_path: Path) -> None:
    d = _orig_ws(tmp_path)
    p = d / "company.yaml"
    p.write_text(p.read_text("utf-8").replace("name: 山本 太一", "name: 佐藤 花子"), "utf-8")
    r = service.validate(service.DEMO_KEY, root=tmp_path)
    assert any("佐藤 花子" in e["message"] for e in r["errors"]), r


def test_missing_people_is_a_warning(tmp_path: Path) -> None:
    d = _orig_ws(tmp_path)
    data = yaml.safe_load((d / "company.yaml").read_text("utf-8"))
    data.pop("people")
    (d / "company.yaml").write_text(yaml.safe_dump(data, allow_unicode=True), "utf-8")
    r = service.validate(service.DEMO_KEY, root=tmp_path)
    assert r["ok"] and any(w["where"] == "people" for w in r["warnings"])


def test_data_without_scope_numbers_warns(tmp_path: Path) -> None:
    d = _orig_ws(tmp_path)
    _orig_edit(d, lambda o: _item(o, "data-conventional-share").update(basis="当社で数えた結果です。"))
    r = service.validate(service.DEMO_KEY, root=tmp_path)
    assert any("集計の範囲" in w["message"] for w in r["warnings"]), r


def test_old_checked_at_warns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _orig_ws(tmp_path)
    monkeypatch.setenv("KIJI_TODAY", "2028-01-15")
    r = service.validate(service.DEMO_KEY, root=tmp_path)
    assert r["ok"] and any("確認日から" in w["message"] for w in r["warnings"]), r
