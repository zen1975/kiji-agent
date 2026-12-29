import json

from click.testing import CliRunner

from kiji_agent import __version__
from kiji_agent.cli import main


def test_info_outputs_json() -> None:
    result = CliRunner().invoke(main, ["info"])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert data["version"] == __version__


def test_version_flag() -> None:
    result = CliRunner().invoke(main, ["--version"])
    assert result.exit_code == 0
    assert __version__ in result.output


def test_commands_in_docs_exist() -> None:
    """手順書と AGENTS.md に書いた `kiji <group> <command>` が、実際にあること。"""
    import re
    from pathlib import Path

    import click

    root = Path(__file__).resolve().parents[1]
    docs = [root / "AGENTS.md", *sorted((root / "skills").glob("*/SKILL.md"))]
    groups = {name: cmd for name, cmd in main.commands.items()}
    seen = 0
    for doc in docs:
        for group, sub in re.findall(r"`kiji ([a-z-]+)(?: ([a-z-]+))?", doc.read_text("utf-8")):
            assert group in groups, f"{doc.name}: kiji {group}"
            cmd = groups[group]
            if sub and isinstance(cmd, click.Group):
                assert sub in cmd.commands, f"{doc.name}: kiji {group} {sub}"
            seen += 1
    assert seen > 20
