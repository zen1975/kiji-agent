"""Claude Code プラグインの形：マニフェスト・マーケットプレイス・ワークフローのスキル。"""

from __future__ import annotations

import importlib.util
import json
import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def _json(rel: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((ROOT / rel).read_text("utf-8"))
    return data


def test_manifest_and_marketplace_agree() -> None:
    plugin = _json(".claude-plugin/plugin.json")
    market = _json(".claude-plugin/marketplace.json")
    version = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]["version"]
    assert plugin["version"] == version
    assert [p["name"] for p in market["plugins"]] == [plugin["name"]]
    assert market["plugins"][0]["source"] == "./"
    server = plugin["mcpServers"]["kiji"]
    assert server["args"][-1] == "kiji-mcp" and "${CLAUDE_PLUGIN_ROOT}" in server["args"]
    assert server["env"]["KIJI_WORKSPACE"].startswith("${CLAUDE_PROJECT_DIR}/")


def test_no_root_mcp_json() -> None:
    # 置くと、clone して開いた人の設定に ${CLAUDE_PLUGIN_ROOT}（プラグインだけの変数）が入ってしまう
    assert not (ROOT / ".mcp.json").exists()


def test_workflow_skill_is_in_sync_with_agents_md() -> None:
    spec = importlib.util.spec_from_file_location("sync", ROOT / "scripts" / "sync_workflow_skill.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    current = (ROOT / "skills" / "workflow" / "SKILL.md").read_text("utf-8")
    assert current == mod.render(), "AGENTS.md を直したら scripts/sync_workflow_skill.py を実行する"


def test_every_skill_has_frontmatter_on_first_line() -> None:
    for p in sorted((ROOT / "skills").glob("*/SKILL.md")):
        text = p.read_text("utf-8")
        assert text.startswith("---\n"), p
        head = text.split("---", 2)[1]
        assert f"name: {p.parent.name}" in head and "description:" in head, p
