"""工程2・3の操作。CLI と MCP はここだけを呼ぶ。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ValidationError

from kiji_agent.db.models import Company, Rules
from kiji_agent.db.rag import Knowledge
from kiji_agent.kw import filter as kwfilter
from kiji_agent.kw import sources
from kiji_agent.kw.models import Candidate, HistoryEntry, Idea, Keywords, Seeds, canon
from kiji_agent.paths import company_dir, repo_root, workspace_root
from kiji_agent.paths import today as paths_today


class NotApprovedError(RuntimeError):
    """人の承認が済んでいない。"""


def _root(root: Path | None) -> Path:
    return root or workspace_root()


def _yaml(path: Path) -> Any:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _dump_yaml(path: Path, model: BaseModel) -> None:
    path.write_text(
        yaml.safe_dump(model.model_dump(mode="json"), allow_unicode=True, sort_keys=False), "utf-8"
    )


def load_seeds(d: Path) -> Seeds:
    p = d / "seeds.yaml"
    return Seeds.model_validate(_yaml(p)) if p.exists() else Seeds()


def load_keywords(d: Path) -> Keywords:
    p = d / "keywords.yaml"
    return Keywords.model_validate(_yaml(p)) if p.exists() else Keywords()


def _ideas_dir(d: Path) -> Path:
    return d / "kw" / "ideas"


def _save_ideas(d: Path, name: str, ideas: list[Idea]) -> Path:
    out = _ideas_dir(d)
    out.mkdir(parents=True, exist_ok=True)
    p = out / f"{name}.json"
    p.write_text(json.dumps([i.model_dump() for i in ideas], ensure_ascii=False, indent=1) + "\n", "utf-8")
    return p


def _approved_seeds(d: Path) -> list[str]:
    seeds = load_seeds(d)
    if not seeds.seeds:
        raise NotApprovedError("seeds.yaml に基本 KW が無い（工程2）")
    if not seeds.approved:
        raise NotApprovedError("seeds.yaml が未承認。使う人の承認（approved: true）を待つ")
    return [s.keyword for s in seeds.seeds]


def ideas_from_csv(key: str, csv_path: Path, seed: str = "", root: Path | None = None) -> dict[str, Any]:
    d = company_dir(key, root)
    _approved_seeds(d)
    ideas = sources.parse_planner_csv(csv_path.read_bytes(), seed=seed)
    p = _save_ideas(d, f"csv-{csv_path.stem}", ideas)
    return {"ideas": len(ideas), "file": str(p)}


def ideas_from_sample(key: str, root: Path | None = None) -> dict[str, Any]:
    """デモ用：同梱のキーワードプランナー形式の CSV（ファイル名＝基本 KW）を取り込む。"""
    d = company_dir(key, root)
    seeds = set(_approved_seeds(d))
    ideas: list[Idea] = []
    for p in sorted((repo_root() / "examples/demo/planner").glob("*.csv")):
        if p.stem in seeds:
            ideas += [
                i.model_copy(update={"source": "sample"})
                for i in sources.parse_planner_csv(p.read_bytes(), seed=p.stem)
            ]
    out = _save_ideas(d, "sample", ideas)
    return {"ideas": len(ideas), "file": str(out)}


def _all_ideas(d: Path) -> list[Idea]:
    out: list[Idea] = []
    for p in sorted(_ideas_dir(d).glob("*.json")):
        out += [Idea.model_validate(x) for x in json.loads(p.read_text("utf-8"))]
    return out


COMMIT_NOTE = "keywords.yaml から commit"


def used_keywords(root: Path | None = None, exclude: str = "") -> set[str]:
    """workspace の全社の履歴と、承認済み keywords.yaml の選定 KW（canon 済み）。"""
    used: set[str] = set()
    companies = _root(root) / "companies"
    if not companies.is_dir():
        return used
    for d in companies.iterdir():
        hist = d / "kw_history.jsonl"
        # 今の keywords.yaml から commit した自社の KW は「この一覧そのもの」。直すときに自分とぶつけない
        mine: set[str] = set()
        if d.name == exclude and (d / "keywords.yaml").is_file():
            mine = {canon(c.keyword) for c in load_keywords(d).candidates if c.status == "selected"}
        if hist.is_file():
            for line in hist.read_text("utf-8").splitlines():
                if line.strip():
                    e = HistoryEntry.model_validate_json(line)
                    if e.note == COMMIT_NOTE and canon(e.keyword) in mine:
                        continue
                    used.add(canon(e.keyword))
        if d.name != exclude and (d / "keywords.yaml").is_file():
            kws = load_keywords(d)
            if kws.approved:
                used |= {canon(c.keyword) for c in kws.candidates if c.status == "selected"}
    return used


def build_context(d: Path) -> kwfilter.Context:
    company = Company.model_validate(_yaml(d / "company.yaml"))
    rules = Rules.model_validate(_yaml(d / "rules.yaml")) if (d / "rules.yaml").exists() else Rules()
    corpus = [company.industry, *company.services, *(f.statement for f in company.facts)]
    kp = d / "knowledge.json"
    if kp.exists():
        corpus += [
            c.heading + " " + c.text for c in Knowledge.model_validate_json(kp.read_text("utf-8")).chunks
        ]
    return kwfilter.Context(
        own_names=[company.name, company.site_url or ""],
        areas=company.areas,
        corpus="\n".join(corpus),
        other_brands=rules.other_brands,
        ng_words=[t.split("（")[0] for t in rules.ng_topics] + [t.term for t in rules.ng_terms],
    )


def _config(root: Path | None) -> kwfilter.FilterConfig:
    return kwfilter.load_config(_root(root) / "config" / "keywords.yaml")


def filter_candidates(key: str, root: Path | None = None) -> dict[str, Any]:
    """候補を絞って keywords.yaml に書く。既に付けた採否と理由は残す。承認済みなら書き換えない。"""
    d = company_dir(key, root)
    current = load_keywords(d)
    if current.approved:
        raise NotApprovedError("keywords.yaml は承認済み。作り直すなら使う人に approved を外してもらう")
    ideas = _all_ideas(d)
    if not ideas:
        raise NotApprovedError("候補が無い。先に kiji kw import を行う")
    cands, dropped = kwfilter.build_candidates(
        ideas, _config(root), build_context(d), used_keywords(root, key)
    )
    prev = {canon(c.keyword): c for c in current.candidates}
    merged = []
    for c in cands:
        old = prev.get(canon(c.keyword))
        merged.append(c.model_copy(update={"status": old.status, "reason": old.reason}) if old else c)
    _dump_yaml(d / "keywords.yaml", Keywords(candidates=merged))
    return {
        "ideas": len(ideas),
        "candidates": len(merged),
        "dropped": dropped,
        "with_warnings": sum(1 for c in merged if c.auto_reasons),
    }


def _check_selected(
    c: Candidate, cfg: kwfilter.FilterConfig, ctx: kwfilter.Context, used: set[str]
) -> list[str]:
    errs = []
    if not c.reason:
        errs.append("選んだ理由（reason）が無い")
    if canon(c.keyword) in used:
        errs.append("使用済み（他社または過去の履歴）")
    hits = kwfilter.brand_check(c.keyword, cfg, ctx)
    if hits and not c.reason:
        errs.append("混入の疑いがあるのに理由が無い: " + " / ".join(hits))
    return errs


def _coverage_issues(seeds: Seeds, kws: Keywords) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    pending = [c.keyword for c in kws.candidates if c.status == "pending"]
    if pending:
        # 手順書は全候補を selected か rejected にするとしている。承認の時点で未判定が残るのは誤り
        (errors if kws.approved else warnings).append(
            {
                "where": "keywords.yaml",
                "message": f"判定していない候補が {len(pending)} 件（selected か rejected にする）",
            }
        )
    if kws.candidates:
        have = {canon(c.seed) for c in kws.candidates if c.seed}
        missing = [s.keyword for s in seeds.seeds if canon(s.keyword) not in have]
        if have and missing:
            warnings.append(
                {"where": "seeds.yaml", "message": "CSV を取り込んでいない基本 KW: " + "、".join(missing)}
            )
    return errors, warnings


def check(key: str, root: Path | None = None) -> dict[str, Any]:
    """seeds.yaml と keywords.yaml を検証する。選んだ KW は混入検査と履歴照合をやり直す。"""
    d = company_dir(key, root)
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    try:
        seeds = load_seeds(d)
        kws = load_keywords(d)
    except (ValidationError, yaml.YAMLError) as e:
        return {
            "ok": False,
            "errors": [{"where": "(全体)", "message": f"形式の誤り: {e.__class__.__name__}"}],
            "warnings": [],
        }
    if not seeds.seeds:
        errors.append(
            {
                "where": "seeds.yaml",
                "message": f"基本 KW が無い（workspace の companies/{key}/seeds.yaml に書く。"
                "形は schemas/seeds.schema.json）",
            }
        )
    elif not seeds.approved:
        warnings.append({"where": "seeds.yaml", "message": "未承認"})
    cfg, ctx, used = _config(root), build_context(d), used_keywords(root, key)
    selected = [c for c in kws.candidates if c.status == "selected"]
    for c in selected:
        errors += [
            {"where": f"keywords.yaml: {c.keyword}", "message": m} for m in _check_selected(c, cfg, ctx, used)
        ]
        if c.auto_reasons:
            warnings.append(
                {"where": f"keywords.yaml: {c.keyword}", "message": "疑いあり: " + " / ".join(c.auto_reasons)}
            )
    if kws.candidates and not selected:
        errors.append({"where": "keywords.yaml", "message": "選んだ KW（status: selected）が無い"})
    if selected and not kws.approved:
        warnings.append({"where": "keywords.yaml", "message": "未承認"})
    e2, w2 = _coverage_issues(seeds, kws)
    errors += e2
    warnings += w2
    return {
        "ok": not errors,
        "selected": [c.keyword for c in selected],
        "errors": errors,
        "warnings": warnings,
    }


def commit(key: str, root: Path | None = None) -> dict[str, Any]:
    """承認済みの選定 KW を kw_history.jsonl に足す（同じ KW は足さない）。"""
    d = company_dir(key, root)
    kws = load_keywords(d)
    if not kws.approved:
        raise NotApprovedError("keywords.yaml が未承認")
    chk = check(key, root)
    if not chk["ok"]:
        raise NotApprovedError(
            "kiji kw check に error がある。直してから commit する: "
            + " / ".join(f"{e['where']}: {e['message']}" for e in chk["errors"])[:500]
        )
    hist = d / "kw_history.jsonl"
    have = set()
    if hist.exists():
        have = {
            canon(HistoryEntry.model_validate_json(x).keyword)
            for x in hist.read_text("utf-8").splitlines()
            if x
        }
    added = []
    with hist.open("a", encoding="utf-8") as f:
        for c in kws.candidates:
            if c.status == "selected" and canon(c.keyword) not in have:
                e = HistoryEntry(
                    keyword=c.keyword, company=key, used_at=paths_today().isoformat(), note=COMMIT_NOTE
                )
                f.write(e.model_dump_json() + "\n")
                added.append(c.keyword)
    return {"added": added}
