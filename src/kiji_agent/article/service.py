"""工程5（執筆）の操作。書くのはエージェントで、ここは形の検証と下見ページの作成だけ。"""

from __future__ import annotations

import html as htmllib
import shutil
from pathlib import Path
from typing import Any

from kiji_agent.article import rules as wrules
from kiji_agent.article.models import article_dirname
from kiji_agent.design.service import article_dir, load_company, load_design, require_selected, tune_writing
from kiji_agent.kw.models import canon
from kiji_agent.paths import company_dir, repo_root, workspace_root
from kiji_agent.qc.service import QcInputError, load_article
from kiji_agent.qc.text import soup


def rules(key: str, keyword: str = "", root: Path | None = None) -> dict[str, Any]:
    """実際に使う文章規則（既定値・workspace・企業の上書きを重ねたもの）。
    KW を渡すと、その記事の設計で上位ページ・自社記事に合わせて調整した値（QC が使う値）を返す。"""
    r = root or workspace_root()
    d = company_dir(key, r)
    _, company_rules = load_company(d)
    if not keyword:
        return wrules.effective(company_rules, r)
    design = load_design(article_dir(key, keyword, r))
    tuned, _ = tune_writing(wrules.effective(company_rules, r), company_rules, d, design.top)
    return tuned


def validate(key: str, keyword: str, root: Path | None = None) -> dict[str, Any]:
    """article.json の形と、事実の id が company.yaml にあるかを確かめる。"""
    r = root or workspace_root()
    adir = article_dir(key, keyword, r)
    errors: list[str] = []
    try:
        a = load_article(adir)
    except QcInputError as e:
        return {"ok": False, "errors": [str(e)]}
    company, _ = load_company(company_dir(key, r))
    if canon(a.keyword) != canon(keyword):
        errors.append(f"keyword が違う: {a.keyword}")
    known = {f.id for f in company.facts}
    errors += [f"company.yaml に無い事実: {f}" for f in a.facts_used if f not in known]
    return {"ok": not errors, "errors": errors}


_PAGE = """<!DOCTYPE html>
<html lang="ja"><head><meta charset="utf-8">
<meta name="robots" content="noindex">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title>
<meta name="description" content="{desc}">
<style>body{{max-width:46rem;margin:2rem auto;padding:0 1rem;line-height:1.9;font-family:sans-serif}}
h2{{border-left:6px solid #3a7;padding-left:.5rem;margin-top:2.5rem}}table{{border-collapse:collapse}}
td,th{{border:1px solid #ccc;padding:.3rem .6rem}}.note{{color:#666;font-size:.85rem}}</style>
</head><body>
<p class="note">下見用（公開しない）。QC の結果は qc.json を見る。</p>
<h1>{title}</h1>
{body}
</body></html>
"""


def _safe(html: str) -> str:
    """下見でも動く中身は出さない（使えないタグと on*/style 属性を外す）。"""
    s = soup(html)
    for t in s.find_all(list(wrules.ALWAYS_FORBIDDEN)):
        t.decompose()
    for t in s.find_all(True):
        for k in [k for k in t.attrs if k.startswith("on") or k == "style"]:
            del t[k]
        href = t.get("href")
        if isinstance(href, str) and not href.startswith(("https://", "http://")):
            del t["href"]
    body = s.body
    return "".join(str(c) for c in body.contents) if body else str(s)


def preview(key: str, keyword: str, root: Path | None = None) -> dict[str, Any]:
    """preview.html を書く（ブラウザで開いて見た目を確かめる用）。"""
    adir = article_dir(key, keyword, root)
    a = load_article(adir)
    page = _PAGE.format(
        title=htmllib.escape(a.title), desc=htmllib.escape(a.meta_description), body=_safe(a.html)
    )
    out = adir / "preview.html"
    out.write_text(page, "utf-8")
    return {"preview": str(out)}


def sample(key: str, keyword: str, root: Path | None = None) -> dict[str, Any]:
    """デモ用：同梱の plan.yaml と article.json の見本を記事ディレクトリに置く（あれば上書きしない）。"""
    src = repo_root() / "examples" / "demo" / "articles" / article_dirname(keyword)
    if not src.is_dir():
        raise FileNotFoundError(f"同梱の見本に無い KW: {keyword}")
    require_selected(company_dir(key, root), keyword)
    adir = article_dir(key, keyword, root)
    adir.mkdir(parents=True, exist_ok=True)
    copied = []
    for name in ("plan.yaml", "article.json"):
        if not (adir / name).exists():
            shutil.copyfile(src / name, adir / name)
            copied.append(name)
    return {"dir": str(adir), "copied": copied}
