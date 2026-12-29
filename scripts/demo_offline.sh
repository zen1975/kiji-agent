#!/usr/bin/env bash
# 同梱のデモで、6工程の道具の部分を最後まで通す（ネットワークも API キーも使わない）。
# これは道具の動作確認（スモークテスト）であって、記事を作る手順ではない。
# 承認（seeds.yaml・keywords.yaml の approved）は本来は使う人が付けるが、ここでは確認用に機械で付ける。
# 使い方: uv sync のあと  uv run bash scripts/demo_offline.sh [作業ディレクトリ]
set -euo pipefail

WS="${1:-$(mktemp -d)}"
export KIJI_WORKSPACE="$WS"
# デモの企業 DB の確認日（2026-12-29）から見た日付に固定する。外すと、1年たつと「出典の確認日」で不合格になる
export KIJI_TODAY="${KIJI_TODAY:-2026-12-30}"
KEY=demo-reform
KW="浴室リフォーム 費用"
D="$WS/companies/$KEY"

step() { printf '\n== %s\n' "$1"; }
# kiji と同じ環境の Python（PyYAML 入り）を使う
PY="$(dirname "$(command -v kiji)")/python"

step "工程1 企業 DB"
kiji db init-demo
kiji db build "$KEY"
kiji db validate "$KEY"

step "工程2 基本 KW（承認は使う人。ここでは確認用に付ける）"
cat > "$D/seeds.yaml" <<'YAML'
approved: true
seeds:
  - {keyword: 浴室リフォーム, reason: 主力サービス}
  - {keyword: キッチンリフォーム, reason: 主力サービス}
  - {keyword: トイレ交換, reason: 主力サービス}
YAML

step "工程3 KW 選出（キーワードプランナー形式の CSV 見本）"
kiji kw sample "$KEY"
kiji kw filter "$KEY"
"$PY" - "$D/keywords.yaml" "$KW" <<'PY'
import sys, yaml
path, kw = sys.argv[1], sys.argv[2]
data = yaml.safe_load(open(path, encoding="utf-8"))
for c in data["candidates"]:
    if c["keyword"] == kw:
        c["status"] = "selected"
        c["reason"] = "主力の浴室で費用の検索意図が明確。料金の事実がある"
    else:
        c["status"] = "rejected"
        c["reason"] = "今回は記事にしない（デモでは1本だけ作る）"
data["approved"] = True
yaml.safe_dump(data, open(path, "w", encoding="utf-8"), allow_unicode=True, sort_keys=False)
PY
kiji kw check "$KEY"
kiji kw commit "$KEY"

step "工程4 設計（同梱の上位ページの保存 HTML）"
kiji design demo "$KEY" "$KW"

step "工程5 執筆（デモでは見本の plan.yaml と article.json を使う）"
kiji article sample "$KEY" "$KW"
kiji design check "$KEY" "$KW"
kiji article validate "$KEY" "$KW"
kiji article preview "$KEY" "$KW"

step "工程6 QC"
kiji qc "$KEY" "$KW"
printf '\nデモ完了: %s\n' "$WS"
