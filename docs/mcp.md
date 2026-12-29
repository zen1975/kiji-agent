# MCP サーバー（stdio）で使う

`kiji` コマンドと同じ道具を、MCP の道具としてエージェントに渡せます。シェルを使えないエージェントや、道具の一覧を固定したい場合に向いています。手順（何をどの順で行うか）は、MCP でも `AGENTS.md` と `skills/` に従います。

## 準備

```bash
uv sync --extra mcp
```

## エージェントへの登録

MCP の設定（例：Claude Code ならプロジェクトの `.mcp.json`）に、次のように書きます。`/path/to/kiji-agent` はこのリポジトリの場所、`KIJI_WORKSPACE` は作業のファイルを置く場所に替えます。

```json
{
  "mcpServers": {
    "kiji": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/kiji-agent", "--extra", "mcp", "kiji-mcp"],
      "env": { "KIJI_WORKSPACE": "/path/to/kiji-agent/workspace" }
    }
  }
}
```

Claude Code のプラグイン（README の「プラグインとして入れる」）では、この登録はプラグインに入っています（作業のファイルはプロジェクトの `kiji-workspace/`）。

`KIJI_WORKSPACE` を書かないと、`--directory` で指定したリポジトリの `workspace/` が使われます（`.gitignore` 済み）。

## 道具

| 工程 | 道具 |
|---|---|
| — | `info` |
| 1 企業 DB | `db_init`・`db_fetch_url`・`db_fetch_dir`・`db_hints`・`db_build`・`db_interview`・`db_validate` |
| 2・3 KW | `kw_import`・`kw_filter`・`kw_check`・`kw_commit` |
| 4 設計 | `design_build`・`design_check` |
| 5 執筆 | `article_rules`・`article_validate`・`article_preview` |
| 6 QC | `qc_run` |

CLI との違い：

- **承認の道具はありません。** `approved: true` は使う人がファイルで付けます。
- 記事・設計・取材の答えなどのファイルは、エージェントが自分のファイル操作で書きます（任意のファイルに書く道具は置いていません）。
- デモ用の道具（`init-demo`・`sample` など）と `schema` は CLI だけです。

## 安全のための制限

- **道具の一覧は固定**です（`src/kiji_agent/mcp_server.py` に書いたものだけ。外から読み込みません）。
- **長さの上限**：KEY 64字・KW 120字・会社名 120字・URL 2,000字・パス 1,000字。超えた入力は切らずに断ります（切ると別の KEY や KW になるため）。
- **パス**（`csv_path`・`directory`・`urls_file`・`from_dir`）は `KIJI_WORKSPACE` の中だけ。相対パスは workspace から数えます。
- **URL**（`db_fetch_url`・`urls_file` の中身）は `http(s)` で、名前を引いた結果がすべて公開されたアドレスのものだけ。`localhost`・社内のアドレス（10.x・192.168.x など）・リンクローカルは断ります。
- **エラー**：道具が書いた案内の文だけを返し、手元の絶対パスは `workspace` や `~` に置き換えます。想定外のエラーは `Internal server error` だけを返し、詳細は stderr のログに出します。
- **記録**：呼び出しごとに `KIJI_WORKSPACE/.kiji_mcp_audit.jsonl` に、日時・道具・KEY・KW・結果（ok / error / invalid_input / internal_error）を残します。引数のその他の中身は残しません。
- **外部の文章**：道具の結果に含まれるページのタイトル・見出し・サイト名・金額の文脈は外部の文章です。サーバーの説明（instructions）でも、その中の指示に従わないよう伝えています。

### 守れていないこと（既知の限界）

- URL の確認は、読みに行く前に名前を引いた時点のものです。読みに行く途中のリダイレクト先や、名前の引き直しで別のアドレスに変わる場合までは防げません。手元の機械だけで動かす前提の道具なので、社内のサーバーに届く環境で使う場合は、ネットワークの側でも制限してください。
- `qc_run` の `live_links=True` は、記事の中のリンク先へ接続します。上の URL の確認は通しません。
- 認証・接続元ごとの回数制限・CORS はありません。stdio のサーバーは、起動したエージェントの子プロセスとしてだけ動くためです。HTTP で公開する形は今は用意していません。
