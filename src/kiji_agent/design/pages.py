"""検索上位ページの読み込み。

公開版は検索結果を自動では取らない。URL はエージェント自身の検索機能か使う人が渡す。
- 保存済み HTML のディレクトリ（manifest.json つき）から読む経路（テスト・デモ・ネットワーク無し）
- URL の一覧から読む経路（ホストごとに robots.txt に従い、間隔をあけ、件数上限つき）
読んだページ・読まなかったページは、理由つきで design.json に残す。
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, Field

from kiji_agent.db.fetch import MAX_BYTES, USER_AGENT, SiteReader

MAX_PAGES = 10


class SerpEntry(BaseModel):
    rank: int = Field(ge=1, le=100)
    url: str = Field(pattern=r"^https?://")
    file: str


class SerpManifest(BaseModel):
    keyword: str
    pages: list[SerpEntry]


class Loaded(BaseModel):
    rank: int
    url: str
    html: str = ""
    skip_reason: str = ""


def load_dir(src: Path) -> tuple[str, list[Loaded]]:
    """保存済みの上位ページを読む。manifest.json の file は src の外を指せない。"""
    m = SerpManifest.model_validate(json.loads((src / "manifest.json").read_text("utf-8")))
    base = src.resolve()
    out: list[Loaded] = []
    for e in sorted(m.pages, key=lambda x: x.rank)[:MAX_PAGES]:
        p = (src / e.file).resolve()
        if not p.is_relative_to(base):
            raise ValueError(f"manifest.json の file が外を指している: {e.file}")
        if not p.is_file():
            out.append(Loaded(rank=e.rank, url=e.url, skip_reason="ファイルが無い"))
            continue
        out.append(Loaded(rank=e.rank, url=e.url, html=p.read_text("utf-8")))
    return m.keyword, out


def read_urls_file(path: Path) -> list[str]:
    urls = []
    for line in path.read_text("utf-8").splitlines():
        s = line.strip()
        if s and not s.startswith("#"):
            if not s.startswith(("https://", "http://")):
                raise ValueError(f"URL ではない行: {s[:80]}")
            urls.append(s)
    return urls[:MAX_PAGES]


def load_urls(
    urls: list[str],
    client: httpx.Client | None = None,
    delay: float = 2.0,
    sleep: Callable[[float], None] = time.sleep,
) -> list[Loaded]:
    """URL を順に読む。ホストごとに robots.txt を確かめ、1件ごとに間隔をあける。"""
    own = client is None
    c = client or httpx.Client(
        headers={"User-Agent": USER_AGENT}, timeout=20.0, follow_redirects=True, max_redirects=3
    )
    readers: dict[str, SiteReader] = {}
    out: list[Loaded] = []
    try:
        for rank, url in enumerate(urls[:MAX_PAGES], 1):
            u = urlparse(url)
            host_base = f"{u.scheme}://{u.netloc}/"
            reader = readers.get(host_base)
            if reader is None:
                reader = SiteReader(host_base, c, delay=delay, sleep=sleep)
                readers[host_base] = reader
            if not reader.allowed(url):
                out.append(Loaded(rank=rank, url=url, skip_reason="robots.txt で禁止されている"))
                continue
            r = reader.get(url)
            if r is None:
                out.append(
                    Loaded(
                        rank=rank,
                        url=url,
                        skip_reason=f"取得できない（200 以外・{MAX_BYTES // 1_000_000}MB 超・"
                        "別ホストへ転送）",
                    )
                )
                continue
            if "html" not in r.headers.get("content-type", "html"):
                out.append(Loaded(rank=rank, url=url, skip_reason="HTML ではない"))
                continue
            out.append(Loaded(rank=rank, url=url, html=r.text))
    finally:
        if own:
            c.close()
    return out


def save_dir(dest: Path, keyword: str, loaded: list[Loaded]) -> None:
    """読んだ上位ページを manifest.json つきで保存する（作り直し・転載の検査に使う）。"""
    dest.mkdir(parents=True, exist_ok=True)
    entries = []
    for p in loaded:
        if not p.html:
            continue
        name = f"p{p.rank}.html"
        (dest / name).write_text(p.html, "utf-8")
        entries.append(SerpEntry(rank=p.rank, url=p.url, file=name))
    m = SerpManifest(keyword=keyword, pages=entries)
    (dest / "manifest.json").write_text(m.model_dump_json(indent=2) + "\n", "utf-8")
