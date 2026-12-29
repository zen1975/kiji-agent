"""工程1の操作。CLI と MCP はここだけを呼ぶ（入口ごとに処理を書き分けない）。

どの関数も JSON にできる dict を返す。
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml
from pydantic import BaseModel, ValidationError

from kiji_agent.article import rules as wrules
from kiji_agent.article.models import Article, Plan
from kiji_agent.db import extract, fetch, rag
from kiji_agent.db.models import Company, OriginalItem, Originals, Rules, Source
from kiji_agent.kw.models import Keywords, Seeds
from kiji_agent.paths import company_dir, repo_root
from kiji_agent.paths import today as paths_today

DEMO_KEY = "demo-reform"

SCHEMA_MODELS: dict[str, type[BaseModel]] = {
    "company.schema.json": Company,
    "rules.schema.json": Rules,
    "style_profile.schema.json": rag.StyleProfile,
    "knowledge.schema.json": rag.Knowledge,
    "article_index.schema.json": rag.ArticleIndex,
    "seeds.schema.json": Seeds,
    "keywords.schema.json": Keywords,
    "originals.schema.json": Originals,
    "plan.schema.json": Plan,
    "article.schema.json": Article,
}


def demo_dir() -> Path:
    return repo_root() / "examples" / "demo"


def _write_json(path: Path, model: BaseModel) -> None:
    path.write_text(json.dumps(model.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n", "utf-8")


def init_company(key: str, name: str = "", root: Path | None = None) -> dict[str, Any]:
    """空の company.yaml と rules.yaml を置く。既にあれば上書きしない。"""
    d = company_dir(key, root)
    d.mkdir(parents=True, exist_ok=True)
    created: list[str] = []
    company_yaml = d / "company.yaml"
    if not company_yaml.exists():
        skeleton = {
            "schema_version": 1,
            "key": key,
            "name": name or "（会社名）",
            "site_url": None,
            "industry": "（業種）",
            "areas": [],
            "services": [],
            "sources": [],
            "facts": [],
        }
        company_yaml.write_text(yaml.safe_dump(skeleton, allow_unicode=True, sort_keys=False), "utf-8")
        created.append("company.yaml")
    rules_yaml = d / "rules.yaml"
    if not rules_yaml.exists():
        rules_yaml.write_text(
            yaml.safe_dump(Rules().model_dump(mode="json"), allow_unicode=True, sort_keys=False), "utf-8"
        )
        created.append("rules.yaml")
    return {"company_dir": str(d), "created": created}


def init_demo(root: Path | None = None) -> dict[str, Any]:
    """同梱の架空企業を workspace に入れる（サイトの保存 HTML の取り込みまで）。"""
    d = company_dir(DEMO_KEY, root)
    d.mkdir(parents=True, exist_ok=True)
    src = demo_dir() / "companies" / DEMO_KEY
    copied = []
    for name in ("company.yaml", "rules.yaml", "originals.yaml"):
        if not (d / name).exists():
            shutil.copyfile(src / name, d / name)
            copied.append(name)
    for doc in sorted((src / "docs").glob("*")):
        (d / "docs").mkdir(exist_ok=True)
        if not (d / "docs" / doc.name).exists():
            shutil.copyfile(doc, d / "docs" / doc.name)
            copied.append(f"docs/{doc.name}")
    manifest = fetch.fetch_from_dir(d, demo_dir() / "site")
    return {"company_dir": str(d), "copied": copied, "pages": len(manifest.pages)}


def fetch_dir(key: str, src: Path, root: Path | None = None) -> dict[str, Any]:
    d = company_dir(key, root)
    manifest = fetch.fetch_from_dir(d, src)
    return {"pages": len(manifest.pages), "articles": sum(p.kind == "article" for p in manifest.pages)}


def fetch_url(key: str, url: str, max_pages: int, delay: float, root: Path | None = None) -> dict[str, Any]:
    d = company_dir(key, root)
    manifest, skipped = fetch.fetch_site(d, url, max_pages=max_pages, delay=delay)
    return {
        "pages": len(manifest.pages),
        "articles": sum(p.kind == "article" for p in manifest.pages),
        "skipped": skipped,
    }


def _pages(d: Path) -> list[tuple[fetch.PageRecord, str]]:
    m = fetch.load_manifest(d)
    base = fetch.sources_dir(d) / "pages"
    return [(p, (base / p.file).read_text(encoding="utf-8")) for p in m.pages]


def hints(key: str, root: Path | None = None) -> dict[str, Any]:
    """ページごとの事実の手がかり（会社概要表の組・電話や料金などの値）。確定はエージェントが行う。"""
    d = company_dir(key, root)
    out = []
    for rec, html in _pages(d):
        _, body = extract.main_content(html)
        found = extract.regex_hints(extract.text_of(body))
        pairs = extract.definition_pairs(body)
        if found or pairs:
            out.append({"url": rec.url, "title": rec.title, "pairs": pairs, "values": found})
    return {"pages": out}


def build(key: str, root: Path | None = None) -> dict[str, Any]:
    """RAG 3層を作り直す。"""
    d = company_dir(key, root)
    pages = _pages(d)
    articles = [(r.url, r.title, h) for r, h in pages if r.kind == "article"]
    style = rag.build_style_profile([h for _, _, h in articles])
    knowledge = rag.build_knowledge([(r.url, r.title, h) for r, h in pages])
    index = rag.build_article_index(articles)
    _write_json(d / "style_profile.json", style)
    _write_json(d / "knowledge.json", knowledge)
    _write_json(d / "article_index.json", index)
    return {
        "pages": len(pages),
        "articles": len(articles),
        "style": {"desu_masu_ratio": style.desu_masu_ratio, "avg_chars": style.avg_chars},
        "knowledge_chunks": len(knowledge.chunks),
        "fact_candidates": sum(len(c.candidates) for c in knowledge.chunks),
        "index_chunks": len(index.chunks),
    }


def _issues(err: ValidationError, file: str) -> list[dict[str, str]]:
    return [
        {"file": file, "where": ".".join(str(x) for x in e["loc"]) or "(全体)", "message": e["msg"]}
        for e in err.errors()
    ]


def _load_yaml(path: Path) -> Any:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _age_note(age: int, max_age: int) -> list[str]:
    if age <= max_age:
        return []
    return [f"確認日から {age} 日たっている（{max_age} 日以内）。内容を確かめ直し、checked_at を更新する"]


def _people_checks(d: Path, company: Company) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    if not company.people:
        warnings.append(
            {
                "file": "company.yaml",
                "where": "people",
                "message": "著者・監修者が無い（記事に誰が書いたかを示せない）",
            }
        )
    src_by = {s.id: s for s in company.sources}
    for p in company.people:
        s = src_by.get(p.source)
        if s and s.kind == "document" and (d / "docs" / s.ref).is_file():
            doc = extract.compact_text((d / "docs" / s.ref).read_text("utf-8"))
            lost = [v for v in (p.name, p.role) if extract.compact_text(v) not in doc]
            if lost:
                errors.append(
                    {
                        "file": "company.yaml",
                        "where": f"people.{p.id}",
                        "message": f"出典の資料 docs/{s.ref} に無い: " + "、".join(lost),
                    }
                )
    return errors, warnings


def _source_checks(d: Path, company: Company) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    fetched = {p.url.rstrip("/") for p in fetch.load_manifest(d).pages}
    today = paths_today()
    max_age = wrules.defaults()["freshness"]["max_age_days"]
    for s in company.sources:
        where = f"sources.{s.id}"
        age = (today - s.checked_at).days
        if age < 0:
            errors.append({"file": "company.yaml", "where": where, "message": "checked_at が未来の日付"})
        for msg in _age_note(age, max_age):
            warnings.append({"file": "company.yaml", "where": where, "message": msg})
        if s.kind == "document" and not (d / "docs" / s.ref).is_file():
            errors.append({"file": "company.yaml", "where": where, "message": f"docs/{s.ref} が無い"})
        if s.kind == "url" and s.ref.rstrip("/") not in fetched:
            warnings.append(
                {"file": "company.yaml", "where": where, "message": "読み取り済みのページに無い URL"}
            )
    return errors, warnings


def _company_checks(d: Path, company: Company) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    if company.key != d.name:
        errors.append({"file": "company.yaml", "where": "key", "message": f"ディレクトリ名 {d.name} と違う"})
    e1, w1 = _source_checks(d, company)
    errors += e1
    warnings += w1
    if not company.facts:
        warnings.append({"file": "company.yaml", "where": "facts", "message": "事実が1件も無い"})
    e2, w2 = _people_checks(d, company)
    errors += e2
    warnings += w2
    # 他社の情報が混ざる事故を防ぐ：自社サイトの外のページを出典にしている・読み取ったページのホストが複数
    own = urlparse(company.site_url).netloc if company.site_url else ""
    for s in company.sources:
        if own and s.kind == "url" and urlparse(s.ref).netloc != own:
            warnings.append(
                {
                    "file": "company.yaml",
                    "where": f"sources.{s.id}",
                    "message": f"自社サイト（{own}）の外のページ。他社の情報でないか確かめる",
                }
            )
    hosts = sorted({urlparse(p.url).netloc for p in fetch.load_manifest(d).pages})
    if len(hosts) > 1:
        warnings.append(
            {
                "file": "sources/manifest.json",
                "where": "pages",
                "message": "読み取ったページのホストが複数: "
                + ", ".join(hosts)
                + "。他社のページが混ざっていないか確かめる",
            }
        )
    return errors, warnings


INTERVIEW = """# 取材シート：{name}

記事の「解決策」と「独自の話題」に使う、この会社だけの一次情報を集めるシートです。
分かる範囲で、具体的に（数字・地名・期間・品名・手順など）書いてください。
書けない項目は空のままで構いません。
お客様のお話を載せるときは、掲載の同意を得ているかを必ず書いてください。
書き終えたら、このファイルを docs/ に置いたままエージェントに渡します。
エージェントが originals.yaml に整理し、
あなたが中身を確かめて承認（approved: true）します。

## 1. 事例（実際に受けた仕事）※3件まで
- お客様の状況・困りごと（地域・建物や状態・時期など）：
- 会社がしたこと（どう判断し、何をしたか）：
- 結果（費用・期間・お客様の変化など）：
- お客様の掲載の同意：あり／なし

## 2. お客様の声 ※同意を得たものだけ
- お客様の言葉（そのまま）：
- 話した人（例：あおば町の60代のご夫婦）：
- 掲載の同意：あり

## 3. 担当者の見解（判断の基準・おすすめする理由）
- よく受ける相談と、そのときの答え：
- その理由（経験から言えること）：
- 話した人（役職・経験年数など）：

## 4. 自社のやり方・こだわり（手順・道具・点検の方法など）
- やり方：
- そうしている理由：

## 5. 自社のデータ（自社で数えた数字）
- 数字（例：昨年の浴室の工事のうち在来工法からの交換の割合）：
- 集計の範囲（期間・件数・数え方）：

## 6. 地域の事情（対応地域ならではのこと）
- 事情（気候・建物の傾向・制度など）：
- そう言える理由：

## 7. 記事の著者・監修者 ※本人の了承を得た人だけ
- 名前（記事に出す表記）：
- 肩書き・資格：
- 経歴・担当（記事に出してよい範囲）：
"""


def interview(key: str, root: Path | None = None) -> dict[str, Any]:
    """取材シート（独自のネタを集める質問）を docs/ に置く。既にあれば上書きしない。"""
    d = company_dir(key, root)
    p = d / "docs" / "interview.md"
    created = False
    if not p.exists():
        name = key
        if (d / "company.yaml").is_file():
            data = _load_yaml(d / "company.yaml") or {}
            name = data.get("name", key) if isinstance(data, dict) else key
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(INTERVIEW.format(name=name), "utf-8")
        created = True
    return {"path": str(p), "created": created}


def load_originals(d: Path) -> Originals | None:
    p = d / "originals.yaml"
    if not p.is_file():
        return None
    return Originals.model_validate(_load_yaml(p) or {})


_BOILERPLATE = ("丁寧", "安心", "親身", "お客様第一", "高品質", "満足", "誠実", "信頼", "真心", "心を込め")
_SCOPE = re.compile(r"\d")
_CONCRETE = re.compile(r"\d|[〇一二三四五六七八九十百千]+(年|件|名|日|回|割)")


def _originals_checks(d: Path, company: Company | None) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    p = d / "originals.yaml"
    if not p.is_file():
        warnings.append(
            {
                "file": "originals.yaml",
                "where": "(全体)",
                "message": "独自のネタが無い。kiji db interview で取材シートを作り、使う人に答えてもらう",
            }
        )
        return errors, warnings
    try:
        o = load_originals(d)
    except yaml.YAMLError:
        return [{"file": "originals.yaml", "where": "(全体)", "message": "YAML として読めない"}], warnings
    except ValidationError as e:
        return _issues(e, "originals.yaml"), warnings
    if o is None:
        return errors, warnings
    if not o.approved:
        warnings.append(
            {
                "file": "originals.yaml",
                "where": "approved",
                "message": "使う人の承認が無い（設計では使わない）",
            }
        )
    srcs = {s.id: s for s in company.sources} if company else {}
    areas = company.areas if company else []
    for it in o.items:
        for kind, msg in _item_issues(d, it, srcs, areas, company is not None):
            (errors if kind == "error" else warnings).append(
                {"file": "originals.yaml", "where": f"items.{it.id}", "message": msg}
            )
    return errors, warnings


def _item_issues(
    d: Path, it: OriginalItem, srcs: dict[str, Source], areas: list[str], has_company: bool
) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    src = srcs.get(it.source)
    if has_company and src is None:
        out.append(("error", f"source が company.yaml に無い: {it.source}"))
    if src is not None and src.kind == "document" and (d / "docs" / src.ref).is_file():
        # 取材メモに無い言葉・数字を独自のネタにしない（作り話を防ぐ）
        doc = extract.compact_text((d / "docs" / src.ref).read_text("utf-8"))
        lost = [v for v in [*it.values, it.quote] if v and extract.compact_text(v) not in doc]
        if lost:
            out.append(("error", f"出典の資料 docs/{src.ref} に無い言葉・値: " + "、".join(lost)))
    if it.kind == "data" and not _SCOPE.search(it.basis):
        out.append(("warning", "集計の範囲（basis）に期間・件数の数字が無い。いつ・何件を数えたかを書く"))
    if it.kind == "case" and not it.consent:
        out.append(("warning", "お客様の事例は掲載の同意を確かめ、得ていれば consent: true にする"))
    text = it.text()
    if not (it.values or _CONCRETE.search(text) or any(a and a in text for a in areas)):
        out.append(
            ("warning", "具体性が低い（数字・地名・期間・品名などが無い）。取材して具体的な要素を足す")
        )
    generic = [b for b in _BOILERPLATE if b in text]
    if generic and len(text) < 80:
        out.append(
            (
                "warning",
                "決まり文句が中心（" + "・".join(generic) + "）。他社でも言える話は独自のネタにならない",
            )
        )
    return out


def validate(key: str, root: Path | None = None) -> dict[str, Any]:
    d = company_dir(key, root)
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    company: Company | None = None
    for name, model in (("company.yaml", Company), ("rules.yaml", Rules)):
        p = d / name
        if not p.exists():
            errors.append({"file": name, "where": "(全体)", "message": "ファイルが無い"})
            continue
        try:
            obj = model.model_validate(_load_yaml(p))
        except yaml.YAMLError:
            errors.append({"file": name, "where": "(全体)", "message": "YAML として読めない"})
            continue
        except ValidationError as e:
            errors += _issues(e, name)
            continue
        if isinstance(obj, Company):
            e2, w2 = _company_checks(d, obj)
            errors += e2
            warnings += w2
            company = obj
    e3, w3 = _originals_checks(d, company)
    errors += e3
    warnings += w3
    return {"ok": not errors, "errors": errors, "warnings": warnings}


def export_schemas(out: Path) -> list[str]:
    out.mkdir(parents=True, exist_ok=True)
    written = []
    for name, model in SCHEMA_MODELS.items():
        (out / name).write_text(
            json.dumps(model.model_json_schema(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        written.append(name)
    return written
