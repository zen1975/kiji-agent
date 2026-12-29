"""企業サイトの公開ページを読み取って、企業ディレクトリの sources/ に保存する。

- 読み取りだけ。robots.txt に従い、同じホストだけを、件数上限と間隔つきで読む。
- 名乗りを偽らない User-Agent を使う。
- ネットワークを使わない経路（保存済み HTML のディレクトリ）も持つ。テストとデモはこちらを使う。
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Literal
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx
from pydantic import BaseModel, Field

from kiji_agent import __version__
from kiji_agent.db.extract import soup_of

USER_AGENT = f"kiji-agent/{__version__} (read-only site reader)"
MAX_BYTES = 3_000_000

PageKind = Literal["page", "article"]

_PRIORITY = re.compile(
    r"(about|company|profile|gaiyou|price|ryokin|fee|cost|menu|course|plan|service|works|case|"
    r"voice|review|faq|q-?a|access|staff|concept|strength|flow|guarantee|hosho)",
    re.I,
)
_SKIP = re.compile(
    r"(wp-admin|wp-content|\.(jpe?g|png|gif|webp|svg|pdf|zip|css|js|xml)$|/tag/|/author/|/feed|/page/\d+)",
    re.I,
)
_ARTICLE_PATH = re.compile(r"/(blog|column|news|post|posts|archives|articles?)/", re.I)


class PageRecord(BaseModel):
    url: str
    file: str = Field(description="sources/pages/ からのファイル名")
    title: str = ""
    kind: PageKind = "page"
    fetched_at: str
    sha256: str


class Manifest(BaseModel):
    base_url: str | None = None
    pages: list[PageRecord] = Field(default_factory=list)


def sources_dir(company: Path) -> Path:
    return company / "sources"


def load_manifest(company: Path) -> Manifest:
    p = sources_dir(company) / "manifest.json"
    if not p.exists():
        return Manifest()
    return Manifest.model_validate_json(p.read_text(encoding="utf-8"))


def _save(company: Path, manifest: Manifest) -> None:
    d = sources_dir(company)
    d.mkdir(parents=True, exist_ok=True)
    (d / "manifest.json").write_text(
        json.dumps(manifest.model_dump(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _now() -> str:
    return datetime.now().astimezone().replace(microsecond=0).isoformat()


def _store(company: Path, manifest: Manifest, url: str, html: str, kind: PageKind) -> PageRecord:
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
    pages = sources_dir(company) / "pages"
    pages.mkdir(parents=True, exist_ok=True)
    name = f"{digest}.html"
    (pages / name).write_text(html, encoding="utf-8")
    soup = soup_of(html)
    title = soup.title.get_text(strip=True) if soup.title else ""
    rec = PageRecord(
        url=url,
        file=name,
        title=title[:200],
        kind=kind,
        fetched_at=_now(),
        sha256=hashlib.sha256(html.encode("utf-8")).hexdigest(),
    )
    manifest.pages = [p for p in manifest.pages if p.url != url] + [rec]
    return rec


def guess_kind(url: str, html: str) -> PageKind:
    """記事（文体と事例の手本になるもの）か、それ以外のページかを URL と構造で見分ける。"""
    if _ARTICLE_PATH.search(urlparse(url).path):
        return "article"
    soup = soup_of(html)
    return "article" if soup.find("article") and len(soup.find_all("h2")) >= 2 else "page"


# ── 保存済み HTML から（ネットワークなし） ─────────────


class LocalEntry(BaseModel):
    url: str
    file: str
    kind: PageKind | None = None


def fetch_from_dir(company: Path, src: Path) -> Manifest:
    """src/manifest.json（[{url, file, kind?}]）に並んだ保存 HTML を取り込む。"""
    entries = [LocalEntry.model_validate(e) for e in json.loads((src / "manifest.json").read_text("utf-8"))]
    manifest = load_manifest(company)
    root = src.resolve()
    for e in entries:
        path = (src / e.file).resolve()
        if not path.is_relative_to(root):
            raise ValueError(f"manifest の file が取り込み元の外を指している: {e.file}")
        html = path.read_text(encoding="utf-8")
        _store(company, manifest, e.url, html, e.kind or guess_kind(e.url, html))
    _save(company, manifest)
    return manifest


def add_document(company: Path, path: Path) -> str:
    """使う人が渡した資料を docs/ に置く。返り値は company.yaml の sources[].ref に書く相対パス。"""
    docs = company / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    dest = docs / path.name
    shutil.copyfile(path, dest)
    return dest.name


# ── 公開サイトから（読み取りだけ） ─────────────────


class SiteReader:
    """同じホストだけを、robots.txt に従って、間隔をあけて読む。"""

    def __init__(
        self,
        base_url: str,
        client: httpx.Client,
        delay: float = 1.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.base = base_url.rstrip("/") + "/"
        self.host = urlparse(self.base).netloc
        self.client = client
        self.delay = delay
        self.sleep = sleep
        self.robots = RobotFileParser()
        self._load_robots()

    def _load_robots(self) -> None:
        try:
            r = self.client.get(urljoin(self.base, "/robots.txt"))
        except httpx.HTTPError:
            self.robots.parse([])
            return
        if r.status_code in (401, 403):
            self.robots.parse(["User-agent: *", "Disallow: /"])
        elif r.status_code == 200:
            self.robots.parse(r.text.splitlines())
        else:
            self.robots.parse([])

    def allowed(self, url: str) -> bool:
        return urlparse(url).netloc == self.host and self.robots.can_fetch(USER_AGENT, url)

    def get(self, url: str) -> httpx.Response | None:
        if not self.allowed(url):
            return None
        try:
            r = self.client.get(url)
        except httpx.HTTPError:
            return None
        finally:
            self.sleep(self.delay)
        if r.status_code != 200 or urlparse(str(r.url)).netloc != self.host or len(r.content) > MAX_BYTES:
            return None
        return r


def _sitemap_urls(reader: SiteReader) -> list[str]:
    urls: list[str] = []
    for name in ("wp-sitemap.xml", "sitemap.xml", "sitemap_index.xml"):
        r = reader.get(urljoin(reader.base, name))
        if r is None:
            continue
        locs = re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", r.text)
        for sub in [u for u in locs if u.endswith(".xml")][:6]:
            sr = reader.get(sub)
            if sr is not None:
                locs += re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", sr.text)
        urls += [u for u in locs if not u.endswith(".xml")]
        if urls:
            break
    return urls


def _link_urls(reader: SiteReader, top_html: str) -> list[str]:
    soup = soup_of(top_html)
    return [urljoin(reader.base, str(a["href"])).split("#")[0] for a in soup.find_all("a", href=True)]


def _pick(base: str, host: str, candidates: list[str], max_pages: int) -> list[str]:
    """同じホスト・重複なし・優先パス順・同じディレクトリは6件まで。"""
    seen: set[str] = set()
    uniq: list[str] = []
    for u in candidates:
        key = u.rstrip("/")
        if urlparse(u).netloc != host or _SKIP.search(u) or key in seen:
            continue
        seen.add(key)
        uniq.append(u)
    uniq.sort(key=lambda u: 0 if u.rstrip("/") == base.rstrip("/") else 1 if _PRIORITY.search(u) else 2)
    per_dir: dict[str, int] = {}
    picked: list[str] = []
    for u in uniq:
        seg = urlparse(u).path.strip("/").split("/")[0] or "(root)"
        if per_dir.get(seg, 0) >= 6:
            continue
        per_dir[seg] = per_dir.get(seg, 0) + 1
        picked.append(u)
        if len(picked) >= max_pages:
            break
    return picked


def fetch_site(
    company: Path,
    base_url: str,
    max_pages: int = 30,
    delay: float = 1.0,
    client: httpx.Client | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[Manifest, list[str]]:
    """公開サイトを読んで保存する。返り値は (manifest, 読めなかった・許可されなかった URL)。"""
    own = client is None
    c = client or httpx.Client(timeout=30.0, follow_redirects=True, headers={"User-Agent": USER_AGENT})
    try:
        reader = SiteReader(base_url, c, delay=delay, sleep=sleep)
        top = reader.get(reader.base)
        candidates = [reader.base, *_sitemap_urls(reader)]
        if top is not None:
            candidates += _link_urls(reader, top.text)
        manifest = load_manifest(company)
        manifest.base_url = reader.base
        skipped: list[str] = []
        for url in _pick(reader.base, reader.host, candidates, max_pages):
            r = top if (url == reader.base and top is not None) else reader.get(url)
            if r is None or "html" not in r.headers.get("content-type", ""):
                skipped.append(url)
                continue
            _store(company, manifest, url, r.text, guess_kind(url, r.text))
        _save(company, manifest)
        return manifest, skipped
    finally:
        if own:
            c.close()
