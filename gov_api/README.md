# gov_api/ — 行政デモ API の共通ランタイム

個人の AI エージェントが、架空の市の模擬窓口に対して手続きを探し、同意を記録し、申請し、結果を照会するための API です。
Cloudflare Workers と D1 で動きます。生成されるアプリ（`app/`）はコードを持たず、**サービスの宣言だけ**を書きます。
宣言には、どの手続きを提供するかに加えて、手続きごとの題名、再利用してよい範囲、申請が保存する項目を書けます（版 2）。
宣言を解釈するのは、ここにあるレビュー済みの実装です。宣言で動かせるのは、固定の安全な枠の内側だけです。

- 扱うのは合成データだけです。住民は固定の架空の人物、入力は固定の選択肢だけで、自由記述の欄はありません。
- 外部への通信はしません。実在の行政機関には接続しません。受付番号と結果は模擬窓口のものです。
- 宣言、リリースの SHA、トークン、マイグレーション済みの D1 のどれかが欠けると、何も提供しません（既定値で動き出すことはありません）。

| ファイル | 内容 |
|---|---|
| `worker.mjs` | Worker の入口（ES モジュール、単一ファイル、依存なし） |
| `migrations/0001_init.sql` | D1 のスキーマ（版 1） |
| `service.schema.json` / `docs/service.v2.schema.json` / `contract.py` | `app/service.json` の JSON Schema（版 1 / 版 2）と、両方の版の Python の検証。版 2 のスキーマは説明用で、配備物には含まれません |
| `smoke.mjs` | Node 20+ で動く MCP クライアント兼スモークテスト |
| `local/` | Cloudflare なしで Worker を実 SQLite ファイルに対して動かす手元用の実行環境（配備しない） |
| `tests/` | `python3 -m ci.checks unit` で実行されるテスト |

## 宣言: `app/service.json`

置き場所は `app/service.json`、Worker に渡す変数は `SERVICE_CONFIG` で、版 1 と版 2 に共通です。どちらの版でも Cloudflare 側の設定は同じです。

### 版 1: 手続きを選ぶだけ

```json
{"version": 1, "procedures": ["move-in", "childbirth"]}
```

- キーは `version` と `procedures` の 2 つだけ。ほかのキーがあると無効です。
- `procedures` は `move-in`（転入届）と `childbirth`（出生届と児童手当）から 1 つ以上、重複なし。部分集合も有効で、並び順は応答にそのまま反映されます。
- 各手続きは固定の題名で、下の表の「枠」の全部（再利用できる範囲の全部、保存できる項目の全部）で動きます。

### 版 2: 手続きごとのワークフローを宣言する

```json
{"version": 2,
 "procedures": ["move-in", "childbirth"],
 "workflows": {
   "move-in":    {"title": "<短い名前>", "reuse": ["identity", "address"], "persist": ["current_address", "address_since"]},
   "childbirth": {"title": "<短い名前>", "reuse": ["identity", "address", "household"], "persist": ["household_members"]}}}
```

上の例は書式の説明です。実際の定義は、生成されるアプリの `app/service.json` が持ちます。

- キーは `version` `procedures` `workflows` の 3 つだけ。`workflows` には `procedures` に書いた手続きと同じ数・同じ ID の項目が必要です（過不足があると無効）。
- 各ワークフローのキーは `title` `reuse` `persist` の 3 つだけ。コード、URL、トークン、住民のデータを書く場所はありません。
- `title`: 手続きの短い名前。1〜40 文字で、使えるのは英字、ひらがな、カタカナ、漢字、半角スペース（先頭・末尾・連続は不可）、`-`、`・`、`ー`、`々`、丸括弧（半角・全角）だけです。
  数字、`.` `/` `:` `@` などの記号、絵文字、全角英数は使えません（URL、トークン、日付、番号を題名に入れられないようにするためです）。
  認証済みのエージェントが `list_procedures` で受け取る題名、送信前のプレビュー、受付の題名になります。
- `reuse`: この手続きで再利用してよい住民情報の範囲。下の表の範囲から重複なしで選び、`identity` は必ず含めます。
  同意に含められる範囲と、`get_reusable_fields` と送信プレビューが返す項目は、ここに書いた範囲までです。
  書かなかった範囲は、同意に含めようとすると `invalid_scope` で拒否され、どの応答にも出ません。
  書いた範囲のうち、表で「必須」のものは同意に必ず必要で、「任意」のもの（`contact`）は住民が選べます。
- `persist`: 受理された申請が次の手続きのために保存する項目。下の表の項目から重複なしで選びます（空の配列なら何も保存しません）。
  項目が属する範囲が `reuse` に入っていることが条件です（`current_address` と `address_since` は `address`、`household_members` は `household`）。
  実際に保存されるのは、ここに書いた項目のうち、送信時に有効な同意がその範囲を含むものだけです。書かなかった項目は保存されず、再利用にも現れません。

| 手続き | `reuse` に書ける範囲 | `persist` に書ける項目 |
|---|---|---|
| `move-in` | `identity`（必須）`address`（必須）`contact`（任意） | `current_address` `address_since` |
| `childbirth` | `identity`（必須）`address`（必須）`household`（必須）`contact`（任意） | `household_members` |

範囲と項目の対応: `identity` = `full_name` `birth_date`、`address` = `current_address` `address_since`、`household` = `household_members`、`contact` = `contact_channel`。

宣言で変えられないもの: 手続きの種類、目的（`purpose`）、選択肢、保存される値の作り方、架空の住民、送り先（模擬窓口）、本人確認・冪等性・住民の分離・監査の規則。これらは `worker.mjs` の固定の実装です。

宣言を変えて配備し直したとき、すでに記録された同意と保存済みの項目には、**いま配備されている宣言**が適用されます。
広い宣言のもとで与えられた同意でも、いまの `reuse` にない範囲の項目は返しません。
いまの宣言で必須の範囲を含まない同意は使えず、`missing_required_scope`（`data.consent_id` つき）になります。撤回してから付与し直します。

### 両方の版に共通の書き方

- 書き方は素直な形に限ります。同じキーの繰り返し、`1.0` のような版の書き方、`\u` などのエスケープは無効です（空白と改行は自由）。
  題名は UTF-8 の文字のまま書きます。全体で 4096 文字以内です。

検証は `python3 -c "from pathlib import Path; from gov_api.contract import service_config_text; print(service_config_text(Path('app/service.json')))"` で行えます。
出力は Worker の `SERVICE_CONFIG` にそのまま渡せる文字列です（キーと配列を決まった順に並べた 1 行の JSON）。Worker も同じ規則で検査し直します。
版 2 の出力は題名を UTF-8 の文字のまま含みます。`\u` に変換すると Worker は受け付けないので、文字列は加工せずに渡してください。
Python 側の検証は `gov_api/contract.py` の 1 か所だけです（`parse_service_config`、`contract_errors`、`service_config_text`）。ほかの部品はこれを呼びます。
無効な宣言には、どのワークフローのどのキーが、何を満たしていないかを理由として返します。

稼働中の API の挙動を決めるのは `app/service.json` に加えて `gov_api/worker.mjs` と `gov_api/migrations/` です。この 2 つだけが変わったリリースも配備の対象です。

## Worker のバインディング

| 名前 | 種別 | 内容 |
|---|---|---|
| `DB` | D1 | 環境ごとに別のデータベース。`migrations/` を適用済みであること |
| `SERVICE_CONFIG` | 変数 | 検証済みの `app/service.json` の JSON 文字列（版 1 または版 2、4096 文字以内） |
| `RELEASE_SHA` | 変数 | 配備するコミットの SHA（小文字 16 進 40 桁） |
| `GOV_DEMO_AGENT_TOKEN_A` / `GOV_DEMO_AGENT_TOKEN_B` | シークレット | 架空住民 A・B の資格情報。印字可能な ASCII 32〜256 文字、空白なし、互いに異なること |

入口は `gov_api/worker.mjs` の既定エクスポートです。Node 互換フラグは不要で、標準の Web API だけを使います。
配備の設定と手順は `deploy/` 側が持ちます。このディレクトリに配備の設定はありません。

## 経路

| 経路 | 認証 | 内容 |
|---|---|---|
| `GET /health` | なし | 稼働状態。秘密は含みません |
| `POST /mcp` | `Authorization: Bearer <トークン>` | MCP（Streamable HTTP、ステートレス、応答は JSON） |

それ以外は 404 です。

### `GET /health`

```json
{"ok": true, "service": "government-x-gov-api", "sha": "<RELEASE_SHA>",
 "contract_version": 1, "procedures": ["move-in", "childbirth"],
 "schema_version": 1, "expected_schema_version": 1,
 "mcp": {"endpoint": "/mcp", "transport": "streamable-http", "stateless": true,
         "protocol_versions": ["2025-06-18", "2025-03-26", "2024-11-05"], "auth": "bearer"},
 "synthetic_only": true,
 "checks": {"release_sha": true, "service_config": true, "agent_tokens": true, "database": true}}
```

`contract_version` は配備されている宣言の版（`1` または `2`）です。題名や範囲は `/health` には出ません（認証後の `list_procedures` が返します）。
`checks` が全部 `true` のときだけ 200 で `ok: true`、1 つでも欠けると 503 です。
`database` は D1 のスキーマの版が Worker の期待する版と一致することを指します。
`/health` が 503 の間、`/mcp` は認証の前に 503 `{"error":"service_not_configured"}` を返します。

### `POST /mcp`

- 1 回の POST に JSON-RPC 2.0 のメッセージを 1 つ。応答は `application/json`（SSE は使いません）。セッション ID はありません。
- `initialize`、`notifications/initialized`（202、本文なし）、`ping`、`tools/list`、`tools/call` に対応します。
  `initialize` は上の 3 つの版のうち要求された版を返し、知らない版には最新を返します。事前の `initialize` がなくても各要求は単独で処理されます。
- JSON-RPC のバッチ（配列）は 400 で拒否します。`GET` と `DELETE` は 405 です。
- `Origin` ヘッダーが付いている場合は、このサービス自身のオリジンと一致するときだけ受け付けます（それ以外は 403）。CORS ヘッダーは返しません。ブラウザー以外のクライアントは `Origin` を送らないので影響を受けません。
- 本文は 64 KiB まで（413）、`Content-Type` は `application/json`（415）。`MCP-Protocol-Version` が未対応の版なら 400。
- トークンが無い・違う場合は 401 と `WWW-Authenticate: Bearer`。

接続の設定例（HTTP ヘッダーを指定できる MCP クライアント）:

```json
{"mcpServers": {"government-x": {"type": "http", "url": "https://<Worker のホスト>/mcp",
  "headers": {"Authorization": "Bearer ${GOV_DEMO_AGENT_TOKEN_A}"}}}}
```

```bash
curl -sS "$GOV_API_URL/mcp" -H "Authorization: Bearer $GOV_DEMO_AGENT_TOKEN_A" -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"list_procedures","arguments":{}}}'
```

固定の Bearer トークンをヘッダーで送れることが接続の条件です。OAuth の発見や動的クライアント登録には対応していません。
Muse など個別の製品での実機接続は、このリポジトリのテストでは確かめていません。

## 住民と資格情報

- トークン A・B が、それぞれ固定の架空住民 1 人を表します。どの住民かはサーバーがトークンから決めます。
  クライアントが住民を指定する引数はなく、内部の住民 ID はどの応答にも出ません。
- 住民どうしのデータ（同意、下書き、受付、保存された項目）は分離されます。他人の受付番号や同意 ID を指定しても `not_found` です。
- スモークテスト専用の架空住民が別に 2 人います。その資格情報は `"smoke_" + hex(HMAC-SHA256(鍵=トークン, "government-x-gov-api/smoke-token/v1"))` で、
  トークン A・B からそれぞれ導出します。追加のシークレットは要りません。スモークテストの書き込みはこの 2 人だけに行われます。

## ツール

| ツール | 書き込み | 引数 | 内容 |
|---|---|---|---|
| `list_procedures` | なし | なし | 宣言された手続きと題名、同意の目的と範囲、受理された申請が保存する項目（`records`）、選べる選択肢 |
| `get_consent_status` | なし | なし | 本人の同意の一覧（有効・撤回済み） |
| `grant_consent` | あり・要確認 | `procedure_id` `purpose` `scopes` `resident_confirmed` | 目的と範囲を明示した同意を記録 |
| `revoke_consent` | あり・要確認 | `consent_id` `resident_confirmed` | 同意を撤回 |
| `get_reusable_fields` | 監査記録のみ | `procedure_id` | 有効な同意の範囲で再利用できる項目と、その出どころ |
| `prepare_submission` | 下書きのみ | `procedure_id` `selections` `idempotency_key` | 送信内容のプレビューと `confirmation_code` を返す。まだ送らない |
| `submit_application` | あり・要確認 | `idempotency_key` `confirmation_code` `resident_confirmed` | 模擬窓口へ送信し、受付番号と結果を返す |
| `get_receipt` | なし | `receipt_number` | 本人の受付の照会 |
| `list_receipts` | なし | なし | 本人の受付の一覧 |

引数はすべて必須で、知らない引数があると拒否します。正確なスキーマは `tools/list` の `inputSchema` が正です。
結果は `content[0].text`（JSON 文字列）と `structuredContent` に同じ内容で入ります。
拒否は `isError: true` と `{"error": {"code", "message", "data"?}}` で返します。

流れと規則:

1. **同意**: `purpose` は手続きの目的と一致し、`scopes` は必須の範囲をすべて含み、その手続きで許される範囲（版 2 では `reuse`）に収まること。`resident_confirmed: true` が必要。
   住民と手続きの組に有効な同意は 1 つだけです。同じ範囲で再度付与すると同じ同意が返り、違う範囲なら `consent_conflict`（先に撤回する）。
   ある手続きの同意で別の手続きの項目は使えません。
2. **準備**: `selections` は `list_procedures` が示した選択肢の ID だけ。有効な同意がなければ `consent_required`。
   同じ `idempotency_key` と同じ内容なら同じ下書き（送信済みなら受付）を返し、内容が違えば `idempotency_conflict`。キーは住民ごとに独立です。
3. **送信**: `resident_confirmed: true` と、準備で得た `confirmation_code` が必要。繰り返しても、同時に何回呼んでも、受付は 1 件で同じ受付番号を返します。
   準備のときの同意が撤回されていれば `consent_revoked` で、何も送られません。
4. **再利用**: 受理された申請が記録した項目（版 1 では転入なら新住所と転入日、出生なら世帯員。版 2 では `persist` に書いた項目）は D1 に残り、
   別の接続や別の手続きから、その手続きの有効な同意の範囲で `get_reusable_fields` と準備のプレビューに `source: "receipt"` と受付番号つきで現れます。
   何が保存されるかは、送信前のプレビューの `will_record` に出ます。
5. **撤回**: 以後その手続きでは再利用も準備も送信もできません。すでに受理された受付の照会は続けられます。

エラーコード: `invalid_arguments` `unknown_procedure` `confirmation_required` `purpose_mismatch` `invalid_scope` `missing_required_scope`
`consent_conflict` `consent_required` `consent_revoked` `invalid_selection` `idempotency_conflict` `not_prepared`
`invalid_confirmation_code` `not_found` `conflict`。

同意の付与・撤回、項目の利用、送信は `audit_events` 表に、目的と本人確認の有無つきで記録されます。

## スモークテスト: `smoke.mjs`

```bash
GOV_API_URL=https://<Worker のホスト> RELEASE_SHA=<配備した SHA> \
GOV_DEMO_AGENT_TOKEN_A=... GOV_DEMO_AGENT_TOKEN_B=... \
SERVICE_CONFIG="$(cat app/service.json)" node gov_api/smoke.mjs      # SERVICE_CONFIG は任意
```

成功なら終了コード 0 で、最後の行が `SMOKE_RESULT {"ok":true,"sha":"...","procedures":[...],"steps":N}`。
失敗なら終了コード 1 で `SMOKE_RESULT {"ok":false,"error":"..."}`。Node 20 以上、追加パッケージなし。

確かめること: `/health` が健全で `sha` が `RELEASE_SHA` と一致し、手続きと宣言の版が `SERVICE_CONFIG`（指定時）と一致すること。
`SERVICE_CONFIG` が版 2 なら、稼働中のサービスがその宣言どおりに動いていること:
題名が一致すること、同意に含められる範囲が `reuse` と一致し、それ以外の範囲の同意が拒否されること、再利用で返る項目が `reuse` の範囲と一致すること、
送信した申請が保存した項目が `persist` と一致し、それ以外を保存していないこと。
トークンなし・誤ったトークンが 401 になること。`initialize`、`notifications/initialized`、`tools/list`、`list_procedures`。
宣言された手続きごとに、確認なしの同意と送信の拒否、同意、準備、送信、再送で同じ受付、別の内容での同じキーの拒否、
新しい接続での受付と再利用項目の照会、前の手続きの受付が次の手続きで再利用されること、別住民から見えないこと、撤回後に再利用できないこと。

開発と本番の両方で、繰り返し実行できます。

- デモ用の住民 A・B に対しては読み取りだけ（認証、`tools/list`、`list_procedures`、他人の受付が見えないことの確認）。同意・受付・保存項目を作らず、変えず、撤回しません。
- 書き込みはスモーク専用の住民 2 人にだけ行います。手続きごとに、同意（その手続きで選べる範囲の全部に付与して最後に撤回）、`smoke-<SHA 先頭 12 桁>-<手続き>` をキーにした申請 1 件、
  その申請が記録する項目、監査記録です。同じ SHA で再実行すると同じ受付が返り、申請は増えません。SHA ごとに申請が 1 件ずつ増えます。
- トークンは環境変数からだけ読み、`GOV_API_URL` のオリジンにだけ送ります。リダイレクトには従いません。出力にトークンは出ません。
  `GOV_API_URL` は `https://` のオリジンだけ（パスなし）。`http://` はループバックに限ります。

`smoke.mjs` は `McpClient` と `runSmoke` をエクスポートしているので、Node のクライアントの見本としても使えます。

## 手元で動かす・テストする

```bash
python3 -m ci.checks unit                      # gov_api/tests を含む全部品のテスト
PYTHONPATH=. python3 -m unittest discover -s gov_api/tests -p 'test*.py'

SERVICE_CONFIG='{"version":1,"procedures":["move-in","childbirth"]}' RELEASE_SHA=$(git rev-parse HEAD) \
GOV_DEMO_AGENT_TOKEN_A=$(openssl rand -hex 32) GOV_DEMO_AGENT_TOKEN_B=$(openssl rand -hex 32) \
node gov_api/local/serve.mjs --db "$TMPDIR/gov.sqlite" --port 8787
```

`local/serve.mjs` は `worker.mjs` をそのまま読み込み、D1 の呼び出し（`prepare` `bind` `first` `all` `run` と、全体が成功するか全体が取り消される `batch`）を
実ファイルの SQLite で実行します。Node 20 以上と Python 3 だけで動き、npm パッケージと Cloudflare のアカウントは要りません。
テストはこの上で、実際の HTTP と MCP の往復、サーバープロセスを入れ替えた後の永続性、同じデータベースファイルを共有する 2 プロセスへの同時要求、
不正な入力、別の住民、繰り返しを確かめます。Cloudflare の実行環境そのもの（workerd と D1）での確認は、配備後の `smoke.mjs` が担います。
