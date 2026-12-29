"""`kiji` コマンドの入口。処理は各工程の service に任せ、ここは引数と JSON 出力だけを扱う。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import click

from kiji_agent import __version__
from kiji_agent.article import service as article
from kiji_agent.article.models import InvalidKeywordError
from kiji_agent.db import service as db
from kiji_agent.design import service as design
from kiji_agent.design.service import ThinDesignError
from kiji_agent.kw import service as kw
from kiji_agent.kw.service import NotApprovedError
from kiji_agent.paths import InvalidKeyError
from kiji_agent.qc import service as qc
from kiji_agent.qc.service import QcInputError

STEPS = ["db", "kw", "design", "article", "qc"]
_ERRORS = (
    InvalidKeyError,
    InvalidKeywordError,
    NotApprovedError,
    ThinDesignError,
    QcInputError,
    ValueError,
    FileNotFoundError,
)


def _out(data: Any) -> None:
    click.echo(json.dumps(data, ensure_ascii=False, indent=2))


def _fail(message: str) -> None:
    _out({"ok": False, "error": message})
    sys.exit(1)


@click.group()
@click.version_option(__version__, prog_name="kiji")
def main() -> None:
    """企業DB → 基本KW → Google広告KW → 設計 → 執筆 → QC を道具として提供する。"""


@main.command()
def info() -> None:
    """版と、使える工程を JSON で出す（エージェントが最初に読む）。"""
    _out({"version": __version__, "steps": STEPS})


@main.group(name="db")
def db_group() -> None:
    """工程1：企業 DB の整理。"""


@db_group.command("init")
@click.argument("key")
@click.option("--name", default="", help="会社名")
def db_init(key: str, name: str) -> None:
    """企業ディレクトリと、空の company.yaml・rules.yaml を作る。"""
    try:
        _out(db.init_company(key, name))
    except InvalidKeyError as e:
        _fail(str(e))


@db_group.command("init-demo")
def db_init_demo() -> None:
    """同梱の架空企業（demo-reform）を workspace に入れる。"""
    _out(db.init_demo())


@db_group.command("fetch")
@click.argument("key")
@click.option("--url", help="企業サイトのトップ URL（読み取りだけ・robots.txt に従う）")
@click.option(
    "--from-dir",
    "from_dir",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    help="保存済み HTML のディレクトリ（manifest.json つき）。ネットワークを使わない",
)
@click.option("--max-pages", default=30, show_default=True, type=click.IntRange(1, 200))
@click.option(
    "--delay",
    default=1.0,
    show_default=True,
    type=click.FloatRange(0.5, 30.0),
    help="1ページごとの間隔（秒）",
)
def db_fetch(key: str, url: str | None, from_dir: Path | None, max_pages: int, delay: float) -> None:
    """企業サイトのページを読み取り、sources/ に保存する。"""
    if bool(url) == bool(from_dir):
        _fail("--url か --from-dir のどちらか1つを指定する")
    try:
        if from_dir:
            _out(db.fetch_dir(key, from_dir))
        elif url:
            _out(db.fetch_url(key, url, max_pages, delay))
    except InvalidKeyError as e:
        _fail(str(e))


@db_group.command("hints")
@click.argument("key")
def db_hints(key: str) -> None:
    """保存したページから、事実の手がかり（会社概要表・電話・料金など）を出す。"""
    _out(db.hints(key))


@db_group.command("build")
@click.argument("key")
def db_build(key: str) -> None:
    """RAG 3層（style_profile・knowledge・article_index）を作り直す。"""
    _out(db.build(key))


@db_group.command("interview")
@click.argument("key")
def db_interview(key: str) -> None:
    """独自のネタを集める取材シートを docs/interview.md に置く（使う人が答える）。"""
    _out(db.interview(key))


@db_group.command("validate")
@click.argument("key")
def db_validate(key: str) -> None:
    """company.yaml・rules.yaml・originals.yaml を検証する。不合格なら終了コード 1。"""
    result = db.validate(key)
    _out(result)
    if not result["ok"]:
        sys.exit(1)


@db_group.command("schema")
@click.option("--out", "out", default="schemas", show_default=True, type=click.Path(path_type=Path))
def db_schema(out: Path) -> None:
    """JSON Schema を書き出す。"""
    _out({"written": db.export_schemas(out)})


@main.group(name="kw")
def kw_group() -> None:
    """工程2・3：基本 KW（seeds.yaml）と、キーワードプランナーの候補からの KW 選出（keywords.yaml）。"""


def _run(fn: Any, *args: Any) -> None:
    try:
        _out(fn(*args))
    except _ERRORS as e:
        _fail(str(e))


@kw_group.command("import")
@click.argument("key")
@click.argument("csv_path", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--seed", default="", help="この CSV の元にした基本 KW")
def kw_import(key: str, csv_path: Path, seed: str) -> None:
    """キーワードプランナーから手で書き出した CSV を候補として取り込む。"""
    _run(kw.ideas_from_csv, key, csv_path, seed)


@kw_group.command("sample")
@click.argument("key")
def kw_sample(key: str) -> None:
    """デモ用：同梱のキーワードプランナー形式の CSV を候補として取り込む。"""
    _run(kw.ideas_from_sample, key)


@kw_group.command("filter")
@click.argument("key")
def kw_filter(key: str) -> None:
    """候補を機械的に絞り、混入の疑いを付けて keywords.yaml に書く（付けた採否と理由は残す）。"""
    _run(kw.filter_candidates, key)


@kw_group.command("check")
@click.argument("key")
def kw_check(key: str) -> None:
    """seeds.yaml と keywords.yaml を検証する。不合格なら終了コード 1。"""
    try:
        result = kw.check(key)
    except (InvalidKeyError, FileNotFoundError, ValueError) as e:
        _fail(str(e))
        return
    _out(result)
    if not result["ok"]:
        sys.exit(1)


@kw_group.command("commit")
@click.argument("key")
def kw_commit(key: str) -> None:
    """承認済みの選定 KW を kw_history.jsonl に記録する。"""
    _run(kw.commit, key)


def _checked(result: dict[str, Any], key: str = "ok") -> None:
    _out(result)
    if not result[key]:
        sys.exit(1)


@main.group(name="design")
def design_group() -> None:
    """工程4：設計（上位ページの見出し・共起語・使える事実・内部リンク候補 → plan.yaml）。"""


@design_group.command("build")
@click.argument("key")
@click.argument("keyword")
@click.option(
    "--from-dir",
    "from_dir",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    help="保存済みの上位ページ（manifest.json つき）。ネットワークを使わない",
)
@click.option(
    "--urls",
    "urls_file",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="上位ページの URL を1行1件で書いたファイル（最大10件・robots.txt に従って読む）",
)
def design_build(key: str, keyword: str, from_dir: Path | None, urls_file: Path | None) -> None:
    """上位ページを読み、design.json と design.md を書く。承認済みの選定 KW だけ。"""
    if bool(from_dir) == bool(urls_file):
        _fail("--from-dir か --urls のどちらか1つを指定する")
    _run(design.build, key, keyword, from_dir, urls_file)


@design_group.command("demo")
@click.argument("key")
@click.argument("keyword")
def design_demo(key: str, keyword: str) -> None:
    """デモ用：同梱の上位ページ（保存 HTML）で設計する。"""
    _run(design.build_demo, key, keyword)


@design_group.command("check")
@click.argument("key")
@click.argument("keyword")
def design_check(key: str, keyword: str) -> None:
    """plan.yaml を検証する。不合格なら終了コード 1。"""
    try:
        result = design.check(key, keyword)
    except _ERRORS as e:
        _fail(str(e))
        return
    _checked(result)


@main.group(name="article")
def article_group() -> None:
    """工程5：執筆（書くのはエージェント。ここは規則の表示・形の検証・下見）。"""


@article_group.command("rules")
@click.argument("key")
@click.argument("keyword", required=False, default="")
def article_rules(key: str, keyword: str) -> None:
    """実際に使う文章規則を出す。KW を付けると、その記事の設計で調整した値（QC が使う値）を出す。"""
    _run(article.rules, key, keyword)


@article_group.command("validate")
@click.argument("key")
@click.argument("keyword")
def article_validate(key: str, keyword: str) -> None:
    """article.json の形と事実の id を確かめる。不合格なら終了コード 1。"""
    try:
        result = article.validate(key, keyword)
    except _ERRORS as e:
        _fail(str(e))
        return
    _checked(result)


@article_group.command("sample")
@click.argument("key")
@click.argument("keyword")
def article_sample(key: str, keyword: str) -> None:
    """デモ用：同梱の plan.yaml と article.json の見本を置く（道具だけで QC まで通す確認用）。"""
    _run(article.sample, key, keyword)


@article_group.command("preview")
@click.argument("key")
@click.argument("keyword")
def article_preview(key: str, keyword: str) -> None:
    """preview.html を書く。"""
    _run(article.preview, key, keyword)


@main.command(name="qc")
@click.argument("key")
@click.argument("keyword")
@click.option("--live-links", is_flag=True, help="本文のリンク先が 200 を返すかをネットワークで確かめる")
def qc_run(key: str, keyword: str, live_links: bool) -> None:
    """工程6：QC。qc.json を書き、NG が1つでもあれば終了コード 1。"""
    try:
        result = qc.run(key, keyword, live_links)
    except _ERRORS as e:
        _fail(str(e))
        return
    _checked(result, "passed")
