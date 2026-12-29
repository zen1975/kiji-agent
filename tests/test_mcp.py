"""stdio MCP サーバーの検査：道具の一覧・デモでの呼び出し・入力の制限・本物の stdio での接続。"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("mcp")

from mcp import Client, StdioServerParameters

from kiji_agent.db import service as db
from kiji_agent.mcp_server import TOOL_NAMES, server

KEY = db.DEMO_KEY
KW = "浴室リフォーム 費用"

# 道具の一覧（増減したら意図した変更かを確かめて、ここを直す）
EXPECTED = {
    "info": [],
    "db_init": ["key", "name"],
    "db_fetch_url": ["key", "url"],
    "db_fetch_dir": ["key", "directory"],
    "db_hints": ["key"],
    "db_build": ["key"],
    "db_interview": ["key"],
    "db_validate": ["key"],
    "kw_import": ["key", "csv_path"],
    "kw_filter": ["key"],
    "kw_check": ["key"],
    "kw_commit": ["key"],
    "design_build": ["key", "keyword"],
    "design_check": ["key", "keyword"],
    "article_rules": ["key"],
    "article_validate": ["key", "keyword"],
    "article_preview": ["key", "keyword"],
    "qc_run": ["key", "keyword"],
}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def demo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KIJI_WORKSPACE", str(tmp_path))
    db.init_demo(root=tmp_path)
    db.build(KEY, root=tmp_path)
    return tmp_path


async def _call(name: str, args: dict[str, Any]) -> Any:
    async with Client(server) as c:
        return await c.call_tool(name, args)


@pytest.mark.anyio
async def test_tool_list_is_static_and_has_no_approval_tool() -> None:
    async with Client(server) as c:
        tools = (await c.list_tools()).tools
    got = {t.name: sorted(t.input_schema.get("required", [])) for t in tools}
    assert got == {k: sorted(v) for k, v in EXPECTED.items()}
    assert set(TOOL_NAMES) == set(got)
    assert not any("approve" in t.name for t in tools)
    assert all(t.description for t in tools)


@pytest.mark.anyio
async def test_call_on_demo_and_audit_log(demo: Path) -> None:
    r = await _call("db_validate", {"key": KEY})
    assert not r.is_error and r.structured_content["ok"]
    rows = [json.loads(x) for x in (demo / ".kiji_mcp_audit.jsonl").read_text("utf-8").splitlines()]
    assert rows[-1]["tool"] == "db_validate" and rows[-1]["status"] == "ok" and rows[-1]["key"] == KEY


@pytest.mark.anyio
async def test_known_errors_are_guidance_without_local_paths(demo: Path) -> None:
    r = await _call("design_check", {"key": KEY, "keyword": KW})
    text = r.content[0].text
    assert r.is_error and str(demo) not in text and str(Path.home()) not in text


@pytest.mark.anyio
async def test_oversize_and_invalid_inputs(demo: Path) -> None:
    r = await _call("db_validate", {"key": "a" * 10_000})
    assert r.is_error and "a" * 100 not in r.content[0].text
    r = await _call("design_check", {"key": KEY, "keyword": "x" * 10_000})
    assert r.is_error and len(r.content[0].text) < 700


@pytest.mark.anyio
async def test_paths_must_stay_in_workspace(demo: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    outside = tmp_path_factory.mktemp("outside") / "ideas.csv"
    outside.write_text("Keyword\n浴室\n", "utf-8")
    for args in ({"csv_path": str(outside)}, {"csv_path": "../../etc/passwd"}):
        r = await _call("kw_import", {"key": KEY, **args})
        assert r.is_error and "workspace" in r.content[0].text


@pytest.mark.anyio
async def test_non_public_urls_are_refused(demo: Path) -> None:
    for url in (
        "http://127.0.0.1/",
        "http://localhost:8080/",
        "http://10.0.0.5/",
        "http://[::1]/",
        "file:///etc",
    ):
        r = await _call("db_fetch_url", {"key": KEY, "url": url})
        assert r.is_error, url
    urls = demo / "urls.txt"
    urls.write_text("http://192.168.0.1/admin\n", "utf-8")
    r = await _call("design_build", {"key": KEY, "keyword": KW, "urls_file": "urls.txt"})
    assert r.is_error


@pytest.mark.anyio
async def test_unexpected_errors_are_generic(demo: Path, monkeypatch: pytest.MonkeyPatch) -> None:

    def boom(key: str, root: Path | None = None) -> dict[str, Any]:
        raise RuntimeError("secret internal detail /var/db")

    monkeypatch.setattr("kiji_agent.mcp_server.db.validate", boom)
    r = await _call("db_validate", {"key": KEY})
    assert r.is_error and "secret" not in r.content[0].text and "Internal server error" in r.content[0].text


@pytest.mark.anyio
async def test_real_stdio_handshake(demo: Path) -> None:
    env = {**os.environ, "KIJI_WORKSPACE": str(demo)}
    params = StdioServerParameters(command=sys.executable, args=["-m", "kiji_agent.mcp_server"], env=env)
    async with Client(params) as c:
        tools = (await c.list_tools()).tools
        r = await c.call_tool("kw_check", {"key": KEY})
    assert len(tools) == len(EXPECTED)
    assert not r.is_error and "errors" in r.structured_content
