"""AGENTS.md から skills/workflow/SKILL.md を作る（プラグインでは AGENTS.md が読まれないため）。

使い方: uv run python scripts/sync_workflow_skill.py   （AGENTS.md を直したら実行する。テストが一致を確かめる）
"""

# ruff: noqa: E501  （HEAD はスキルの本文。Markdown の1行を折らない）
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

HEAD = """---
name: workflow
description: kiji の記事制作の全体の手順と守ること。会社の SEO 記事を作る・企業 DB を整理する・KW を選ぶ・設計・執筆・QC をするときに最初に読む。各工程の手順書（company-db・seed-kw・ads-kw・design・write・qc）の前提。
---

<!-- このファイルは scripts/sync_workflow_skill.py が AGENTS.md から作る。直接直さない。 -->

## プラグインで使うとき

- 道具は MCP の道具（`kiji` サーバー）で使う。手順書の `kiji <まとまり> <名前>` は、同じ名前の道具に読み替える（対応は下の「最初に `kiji info`」の段落）。
- 作業のファイルは、プロジェクトの `kiji-workspace/` にできる（`companies/<key>/…`）。手順書の `workspace/` はここのこと。
- 手順書が指すリポジトリのファイル（`schemas/`・`docs/`・`examples/`・`config/`）は、道具 `info` が返す `repo_root` の下にある。
- デモ（`scripts/demo_offline.sh`・`kiji … sample`）は CLI だけ。プラグインでは使わない。

"""


def render() -> str:
    body = (ROOT / "AGENTS.md").read_text("utf-8")
    lines = body.splitlines()
    if lines and lines[0].startswith("# "):
        lines = lines[1:]
    return HEAD + "\n".join(lines).lstrip("\n") + "\n"


def main() -> None:
    out = ROOT / "skills" / "workflow" / "SKILL.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(), "utf-8")
    print(f"wrote {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
