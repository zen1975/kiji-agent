"""工程6（QC）の操作。CLI と MCP はここだけを呼ぶ。

`run` は qc.json を書き、NG が1つでもあれば passed=false を返す（CLI は終了コード 1）。
材料（design.json・article.json）が無いときは合格にせず、エラーにする。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import yaml
from pydantic import ValidationError

from kiji_agent.article import rules as wrules
from kiji_agent.article.models import Article, Plan
from kiji_agent.db import fetch
from kiji_agent.db import service as dbservice
from kiji_agent.db.extract import main_content
from kiji_agent.db.rag import ArticleIndex
from kiji_agent.design import pages as dpages
from kiji_agent.design import vocab
from kiji_agent.design.service import article_dir, existing_articles, load_company, load_design, tune_writing
from kiji_agent.kw import filter as kwfilter
from kiji_agent.kw.models import HistoryEntry, canon
from kiji_agent.paths import company_dir, workspace_root
from kiji_agent.qc import checks
from kiji_agent.qc import text as qtext


class QcInputError(RuntimeError):
    """QC の材料が足りない・形が違う。"""


def load_article(adir: Path) -> Article:
    p = adir / "article.json"
    if not p.is_file():
        raise QcInputError("article.json が無い（工程5）")
    try:
        return Article.model_validate_json(p.read_text("utf-8"))
    except ValidationError as e:
        raise QcInputError(f"article.json の形が違う: {str(e)[:500]}") from e


def _known_urls(d: Path) -> set[str]:
    urls = {p.url for p in fetch.load_manifest(d).pages}
    ip = d / "article_index.json"
    if ip.is_file():
        urls |= {c.url for c in ArticleIndex.model_validate_json(ip.read_text("utf-8")).chunks}
    return urls


def _others(root: Path, d: Path, adir: Path) -> list[tuple[str, str]]:
    """比べる相手：自社の既存記事（読み取り済み）と、workspace 内のほかの article.json。"""
    out: list[tuple[str, str]] = []
    base = fetch.sources_dir(d) / "pages"
    for p in fetch.load_manifest(d).pages:
        if p.kind == "article" and (base / p.file).is_file():
            out.append((p.url, qtext.plain(main_content((base / p.file).read_text("utf-8"))[1])))
    companies = root / "companies"
    for f in sorted(companies.glob("*/articles/*/article.json")):
        if f.parent.resolve() == adir.resolve():
            continue
        try:
            a = Article.model_validate_json(f.read_text("utf-8"))
        except ValidationError:
            continue
        out.append((str(f.relative_to(root)), qtext.plain(a.html)))
    return out


def _used_elsewhere(root: Path, key: str) -> set[str]:
    used: set[str] = set()
    for hist in (root / "companies").glob("*/kw_history.jsonl"):
        for line in hist.read_text("utf-8").splitlines():
            if line.strip():
                e = HistoryEntry.model_validate_json(line)
                if e.company != key:
                    used.add(canon(e.keyword))
    return used


def _plan(adir: Path) -> Plan | None:
    p = adir / "plan.yaml"
    if not p.is_file():
        return None
    try:
        return Plan.model_validate(yaml.safe_load(p.read_text("utf-8")))
    except (ValidationError, yaml.YAMLError):
        return None


def _originals(d: Path) -> dict[str, Any]:
    try:
        return {"originals": dbservice.load_originals(d)}
    except (ValidationError, yaml.YAMLError):
        return {"originals": None, "originals_error": "originals.yaml の形が違う（kiji db validate で直す）"}


def _top_texts(adir: Path) -> list[tuple[str, str]]:
    serp = adir / "serp"
    if not (serp / "manifest.json").is_file():
        return []
    _, loaded = dpages.load_dir(serp)
    return [(p.url, qtext.plain(main_content(p.html)[1])) for p in loaded if p.html]


def _parent_text(d: Path, root: Path, url: str) -> str | None:
    """親記事の本文：読み取り済みの自社記事か、workspace の記事。"""
    base = fetch.sources_dir(d) / "pages"
    for p in fetch.load_manifest(d).pages:
        if p.url.rstrip("/") == url.rstrip("/") and (base / p.file).is_file():
            return qtext.plain(main_content((base / p.file).read_text("utf-8"))[1])
    f = root / url / "article.json"
    if not url.startswith("http") and f.is_file():
        return qtext.plain(Article.model_validate_json(f.read_text("utf-8")).html)
    return None


def _sibling_texts(d: Path, root: Path, adir: Path) -> list[tuple[str, str]]:
    """同じ会社の他の記事の本文（読み取り済みの自社記事と workspace の記事）。"""
    out = [(n, t) for n, t in _others(root, d, adir) if n.startswith("http")]
    for f in sorted((d / "articles").glob("*/article.json")):
        if f.parent.resolve() == adir.resolve():
            continue
        try:
            out.append(
                (
                    str(f.relative_to(root)),
                    qtext.plain(Article.model_validate_json(f.read_text("utf-8")).html),
                )
            )
        except ValidationError:
            continue
    return out


def _other_names(root: Path, key: str) -> list[str]:
    names = []
    for f in sorted((root / "companies").glob("*/company.yaml")):
        if f.parent.name == key:
            continue
        try:
            data = yaml.safe_load(f.read_text("utf-8")) or {}
        except yaml.YAMLError:
            continue
        if isinstance(data, dict) and isinstance(data.get("name"), str):
            names.append(data["name"])
    return names


def _titles(root: Path, adir: Path) -> list[tuple[str, str]]:
    out = []
    for f in sorted((root / "companies").glob("*/articles/*/article.json")):
        if f.parent.resolve() == adir.resolve():
            continue
        try:
            out.append((str(f.relative_to(root)), Article.model_validate_json(f.read_text("utf-8")).title))
        except ValidationError:
            continue
    return out


def live_status(urls: list[str], client: httpx.Client | None = None) -> dict[str, int]:
    """リンク先を robots.txt に従って1件ずつ確かめる（--live-links のときだけ）。"""
    own = client is None
    c = client or httpx.Client(
        headers={"User-Agent": fetch.USER_AGENT}, timeout=15.0, follow_redirects=True, max_redirects=3
    )
    out: dict[str, int] = {}
    readers: dict[str, fetch.SiteReader] = {}
    try:
        for u in dict.fromkeys(urls):
            p = urlparse(u)
            base = f"{p.scheme}://{p.netloc}/"
            reader = readers.get(base)
            if reader is None:
                reader = readers[base] = fetch.SiteReader(base, c, delay=1.0)
            if not reader.allowed(u):
                out[u] = -1  # robots.txt で確かめられない
                continue
            try:
                out[u] = c.get(u).status_code
            except httpx.HTTPError:
                out[u] = 0
            reader.sleep(reader.delay)
    finally:
        if own:
            c.close()
    return out


def run(key: str, keyword: str, live_links: bool = False, root: Path | None = None) -> dict[str, Any]:
    r = root or workspace_root()
    d = company_dir(key, r)
    adir = article_dir(key, keyword, r)
    design = load_design(adir)
    article = load_article(adir)
    if canon(article.keyword) != canon(keyword):
        raise QcInputError(f"article.json の keyword が違う: {article.keyword}")
    company, rules = load_company(d)
    # 設計のときと同じ調整（上位ページ・自社記事に合わせた下限）を、いまの rules.yaml に当てて使う
    writing, _ = tune_writing(wrules.effective(rules, r), rules, d, design.top)
    link_status = None
    if live_links:
        hrefs = [t.get("href") for t in qtext.soup(article.html).find_all("a")]
        link_status = live_status([h for h in hrefs if isinstance(h, str) and h.startswith("http")])
    inputs = checks.Inputs(
        article=article,
        company=company,
        rules=rules,
        design=design,
        writing=writing,
        known_urls=_known_urls(d),
        others=_others(r, d, adir),
        kw_used=canon(keyword) in _used_elsewhere(r, key),
        link_status=link_status,
        plan=_plan(adir),
        top_texts=_top_texts(adir),
        parent_text=(
            _parent_text(d, r, design.relation.parent.url)
            if design.relation.verdict == "子記事" and design.relation.parent
            else None
        ),
        siblings=existing_articles(d, r, skip=adir),
        sibling_texts=_sibling_texts(d, r, adir),
        other_company_names=_other_names(r, key),
        titles_elsewhere=_titles(r, adir),
        stop=vocab.load_stopwords(r),
        **_originals(d),
    )
    items = checks.run_all(inputs, kwfilter.load_config(r / "config" / "keywords.yaml"))
    ng = [i for i in items if i.status == "NG"]
    result = {
        "keyword": keyword,
        "company": key,
        "checked_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "passed": not ng,
        "ng": [i.name for i in ng],
        "not_run": [i.name for i in items if i.status == "未実施"],
        "items": [i.as_dict() for i in items],
    }
    (adir / "qc.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", "utf-8")
    return result
