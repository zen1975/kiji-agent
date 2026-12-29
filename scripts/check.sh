#!/usr/bin/env bash
# 検査一式。ローカルで1コマンドで回す（公開後は同じ内容を GitHub Actions でも回す）。
#   bash scripts/check.sh            … 通常
#   bash scripts/check.sh --release  … 公開前の最終検査（禁止語の一覧が必須）
set -uo pipefail
cd "$(dirname "$0")/.."

release=""
[ "${1:-}" = "--release" ] && release="--release"

fail=0
step() {
  local name="$1"; shift
  printf '\n== %s\n' "$name"
  if "$@"; then echo "OK: $name"; else echo "NG: $name"; fail=1; fi
}

step "ruff (lint)"     uv run --extra mcp ruff check .
step "ruff (format)"   uv run --extra mcp ruff format --check .
step "mypy"            uv run --extra mcp mypy
step "pytest"          uv run --extra mcp pytest -q
step "デモ（工程1〜6）"   bash -c 'd=$(mktemp -d) && uv run --extra mcp bash scripts/demo_offline.sh "$d" >"$d.log" 2>&1 || { tail -30 "$d.log"; exit 1; }'
step "pip-audit"       uv run --extra mcp pip-audit --progress-spinner off
step "gitleaks"        gitleaks dir . --no-banner --redact
step "禁止語"          uv run --extra mcp python scripts/forbidden_check.py $release
if [ -n "$release" ]; then
  step "未決定の残り（TODO-）" bash -c '! grep -rn "TODO-" --include=LICENSE --include="*.toml" --include="*.md" . | grep -v "^./.venv"'
fi

printf '\n'
if [ "$fail" -eq 0 ]; then echo "検査一式: すべて OK"; else echo "検査一式: NG あり"; fi
exit "$fail"
