# 開発環境と本番環境への配備（Cloudflare Pages、チーム限定）

`app/`（静的ファイルだけ）を、Cloudflare Pages の **開発環境（dev）** と **本番環境（production）** に配備する。
workflow は `.github/workflows/release.yml`、判定は `deploy/release.py`（標準ライブラリのみ）。

リリースは人の操作なしで進む。PR 番号の指定、ボタン、承認、PR ごとの設定 PR は要らない。

| きっかけ | 動き |
|---|---|
| `main` の CI（`pr-checks`）が成功 | 前回の本番版より後に `app/` を変えた PR をすべて集める → dev に配備 → PR を1件ずつ dev で検証 → 全件成功なら同じ SHA・同じ成果物を本番へ |
| 30分ごとの定期実行 | 同じ処理。失敗した回のやり直しと、あとから設定が揃った場合の拾い上げを兼ねる |
| Actions の `release` を手動実行（入力なし） | 同じ処理を今すぐ行う。通常は不要 |

## 何が自動で決まるか

- **候補**：実行時点の `main` の先頭コミット。CI の完了で始まった回は、CI が検証したコミットと一致するときだけ進む。失敗した CI、フォークや PR の CI、`main` が先へ進んだあとの古いコミットは、何も配備せず緑のまま `skipped` で終わる（新しいコミットの回が拾う）。
- **対象の PR**：GitHub の Deployments にある「成功した最後の本番配備」の SHA から候補までに `app/` を変えたコミットを調べ、その PR をすべて対象にする。初回は `app/` の履歴すべて。PR を通っていない `app/` の変更が1つでもあれば止まる。
- **PR ごとの検証内容**：次の順で決める。どちらもなければ止まる（「トップページが 200 を返す」のような一般的な確認では通さない）。
  1. 候補の SHA にある `deploy/release-checks/<PR番号>.json`（従来の宣言。同梱の `15.json` はこの形）。
  2. PR が `Closes #N` で閉じる Issue の「## 完了条件」にある定型の行。受付（`intake/`）が要求を整形するときに書く。

     ```
     - [ ] トップページのHTMLに「受付時間は9時から17時です。」がそのまま書かれ、画面に表示される
     ```

     `「」` の中の文言が dev のトップページ（`/`）の応答に含まれることを確認する。期待値は実装より前に Issue に書かれた文言で、生成されたアプリからは読み取らない。Issue はリポジトリのメンバーが、PR より前に作成したものに限る。定型以外の文は解釈しない。
- ほかの PR と同じ確認があってもよいが、その PR だけの確認が1つ以上必要。

宣言ファイルに書けるのは `name`、`path`（サイト内のパス）、`contains`（応答に含まれるはずの文言、1〜10個）、任意の `status`（既定 200）だけ。コマンドは書けない。

実行の Summary に、候補の SHA、対象の PR、検証内容の出どころ、PR ごとの検証結果、URL、本番の配備結果が出る。

本番が始まらない条件（どれか1つでも）：

- 対象の PR のどれかで、最新の CI の `factory-ci`（発行元 `github-actions`）が success でない（失敗・skipped・未完了を含む）
- 対象の PR のどれかに検証内容がない・形式が違う・その PR だけの確認がない
- PR を通っていない `app/` の変更がある
- dev での確認が1つでも失敗・未実行
- 検証の前後で dev が別の版に変わった、成果物が検証したものと違う

何も配備せずに緑で終わる場合：

- `waiting`：Cloudflare の variables か `app/index.html` がまだない（手動実行のときだけエラーにする）
- `skipped`：CI が成功した `main` の先頭でない、すでに本番と同じ、本番版から `app/` の変更がない

配備するのは固定した SHA と、最初に1回だけ作った成果物。実行中に `main` が進んでも変わらない。
実行は1本ずつ順に動く。同じきっかけを何度受け取っても、本番と同じ版を配備し直すことはない。

## 行政手続き API（`app/service.json` があるとき）

`app/service.json` は、生成されたアプリが「審査済みの共通ランタイム `gov_api/` を使う」と宣言するファイルです（形と検証は `gov_api/README.md`、選ばれ方は `runner/README.md`）。候補のコミットにこのファイルがあるときだけ、同じリリースの中で API も配備します。ないときは従来どおりの静的サイトで、下の `GOV_*` の設定は読みません。ファクトリー画面（`factory-pages`）にも関係しません。

| 段階 | 行うこと |
|---|---|
| candidate | `gov_api/` から Worker 本体・`smoke.mjs`・`migrations/`・公開スキーマだけを取り出し、宣言と SHA を添えた束（artifact `api`）を1回だけ作る。テスト、手元用のコード、設定ファイルは入れない。secret は使わない |
| dev | 束のダイジェストを照合 → D1 のマイグレーションを適用 → Worker を配備 → `/health` を確認 → `smoke.mjs` を実行。ここまで通ってから Pages に画面を配備し、PR ごとの検証へ進む |
| production | 検証結果（verdict）が「この束を dev で証明した」と記録しているときだけ、同じ束で同じ手順を本番の Worker と D1 に行う。そのあとで画面を配備する |

- **健全の条件**：`/health` が `ok: true` で、`sha` が候補の SHA と一致し、`schema_version` が束のマイグレーションの数と一致し、`procedures` と `contract_version` が宣言と一致すること。画面の文言や `/health` だけでは通しません。`smoke.mjs`（架空住民2人が MCP 経由で申請を書き、読み戻し、再実行しても増えないことを確かめる）の成功が必要です。
- **宣言の受け渡し**：Worker の変数 `SERVICE_CONFIG` には、`gov_api/contract.py` の `service_config_text` が検証して出力した文字列をそのまま渡します。version 2 の `workflows`（アプリが定義した手続きの名前・再利用する範囲・保存する項目）も削らずに渡り、`smoke.mjs` が Worker の応答と突き合わせます。version 1 の宣言を持つ以前のアプリも、そのまま配備できます。`RELEASE_SHA` は候補の SHA です。wrangler の設定はリリースがその場で生成し、リポジトリの設定ファイルは読みません。
- **トークンの送り先**：`GOV_API_URL` は `https://<Worker 名>.<アカウントのサブドメイン>.workers.dev` の形だけを受け付けます（独自ドメインは不可）。さらに、このジョブ自身の Cloudflare 資格情報で行った `wrangler deploy` が報告した URL と一致したときだけ、`/health` と `smoke.mjs` を実行します。架空住民のトークンは `smoke.mjs` にだけ渡し、wrangler には渡しません。配備トークンと Access のトークンは `smoke.mjs` に渡しません。`smoke.mjs` はリダイレクトに従いません。出力に含まれたトークンは伏せます。
- **dev と本番の分離**：Worker 名は `government-x-agent-dev` / `government-x-agent-prod` に固定です。本番では、マイグレーションを適用する前に、Worker・URL・D1 の ID が dev と異なることを確かめます。
- **ランタイムだけの変更**：宣言のあるアプリでは、前回の本番版より後に `gov_api/` だけを変えた PR もリリースの対象です。その PR の検証は「dev でこの束が健全で `smoke.mjs` が通った」という証明で、画面の文言では代用できません（宣言ファイルにこの検証を書くことはできません）。調べる範囲は「API を配備した最後の本番版」より後です。本番版に宣言がなかった（静的サイトだった）ときは `gov_api/` の履歴すべてを調べるので、静的サイトのリリースが通り過ぎたランタイムの変更も、マージ済みの PR と CI の成功が必要です。宣言のないサイトでは、`gov_api/` の変更だけではリリースしません。
- **要求との一致**：PR が閉じる Issue が API を選択している（`<!-- intake-capabilities-v1:… -->` に `citizen-agent-mcp`）のに候補に宣言がなければ止まります。Issue が手続きを名指ししている（`<!-- intake-agent-procedures-v1:… -->`）ときは、いちばん新しい名指しと候補の宣言が一致しなければ止まります。
- **設定がまだないとき**：宣言があるのに `GOV_*` のどれかが未設定なら、dev のジョブが **何も配備せずに赤で止まり**、足りない名前を表示します（値は表示しません）。本番は始まりません。設定が入ると、次の定期実行がそのまま進めます。障害対応（`resilience/`）はこれを外部要因として扱い、アプリの修正は試みません。

## 管理者（sota）が行う設定

### Cloudflare

1. Pages のプロジェクトを Direct Upload で **2つ** 作る（dev 用と本番用。production ブランチはどちらも `main`）。
2. Access のアプリケーションで、それぞれ `<ホスト>` と `*.<ホスト>` をチームメンバーだけに限定する。
3. dev 用の Access サービストークンを作り、dev のアプリケーションに Service Auth のポリシーを追加する（PR ごとの検証が dev の中身を読むために必須）。
4. API トークンを **2つ** 作る（権限は Account / Cloudflare Pages / Edit だけ）。dev 用と本番用で別のトークンにする。

### GitHub

Environment を2つ作る：**`dev`** と **`production`**。承認者（required reviewers）は付けない。

| Environment | 種類 | 名前 | 必須 |
|---|---|---|---|
| `dev` | secret | `CLOUDFLARE_API_TOKEN` | 必須 |
| `dev` | secret | `CF_ACCESS_CLIENT_ID`、`CF_ACCESS_CLIENT_SECRET` | リリースに必須 |
| `production` | secret | `CLOUDFLARE_API_TOKEN` | 必須 |
| `production` | secret | `CF_ACCESS_CLIENT_ID`、`CF_ACCESS_CLIENT_SECRET` | 任意（配備後に本番の SHA を自動で照合する） |

リポジトリの variables（秘密でない値だけ）：

| 名前 | 値 |
|---|---|
| `CLOUDFLARE_ACCOUNT_ID` | アカウントの ID（16進32文字） |
| `CF_ACCESS_TEAM_DOMAIN` | `<team>.cloudflareaccess.com` |
| `DEV_PAGES_PROJECT`、`DEV_URL` | dev のプロジェクト名と `https://<ホスト>` |
| `PROD_PAGES_PROJECT`、`PROD_URL` | 本番のプロジェクト名と `https://<ホスト>` |

dev と本番に同じプロジェクト名や同じホストを入れると、実行は何も配備せずに失敗する。
secret を先に、variables を最後に入れる。dev と本番の variables が揃うまで、自動の実行は緑のまま「waiting」で終わり、Cloudflare には何も送らない。揃ったあとは、次の定期実行（30分以内）が何もしなくてもリリースを始める。

### 行政手続き API を使うアプリのための設定（#51）

宣言のあるアプリをリリースするときだけ必要です。Worker と D1 は管理者が先に作ります（リリースは作成しません）。

| Environment | Worker 名 | D1 名 |
|---|---|---|
| `dev` | `government-x-agent-dev` | `government-x-agent-dev` |
| `production` | `government-x-agent-prod` | `government-x-agent-prod` |

| Environment ごと | 種類 | 名前 | 値 |
|---|---|---|---|
| `dev`、`production` | variable | `GOV_API_WORKER` | 上の Worker 名 |
| `dev`、`production` | variable | `GOV_API_URL` | `https://<Worker 名>.<サブドメイン>.workers.dev` |
| `dev`、`production` | variable | `GOV_D1_DATABASE_ID` | その環境の D1 の ID（UUID） |
| `dev`、`production` | secret | `GOV_API_DEPLOY_TOKEN` | この Worker と D1 を更新できる API トークン。なければ既存の `CLOUDFLARE_API_TOKEN` を使う |
| `dev`、`production` | secret | `GOV_DEMO_AGENT_TOKEN_A`、`GOV_DEMO_AGENT_TOKEN_B` | 架空住民 A・B の資格情報。環境ごと・住民ごとに別の値（印字可能な ASCII 32〜256 文字、空白なし） |

- 同じ名前の `GOV_DEMO_AGENT_TOKEN_A` / `_B` を、Worker 側のシークレットにも同じ値で設定します（`wrangler secret put`、または画面）。リリースは Worker のシークレットを書き換えません。値が違うと `smoke.mjs` が失敗します。
- D1 の binding 名は `DB` です。リリースが生成する設定がこの名前で結び付けます。
- これらの値は `dev` / `production` の Environment にだけ置きます。PR の CI（`pr-checks`）と candidate のジョブは secret を一切受け取りません。アプリ（`app/`）にも書きません。

### 完了の確認

1. 設定前：`main` の CI が成功したあとの `release` の実行が緑で、Summary に waiting と出る。
2. 未ログインのブラウザで `DEV_URL` と `PROD_URL` がどちらも Access のログイン画面になる。
3. 設定後、次の定期実行で `dev` と `production` が同じ SHA で動き、Summary に PR ごとの検証表が出る。Deployments に両方の記録が残る。
4. 検証内容のない PR が混ざると `dev` も `production` も始まらず、Summary に理由が出る。

## 失敗したとき

| 表示 | 対処 |
|---|---|
| `no behaviour check` | その PR が閉じる Issue の完了条件に定型の行がない（または Issue を閉じていない）。`deploy/release-checks/<PR番号>.json` を追加する PR をマージすると、次の回で進む |
| `has no check of its own` | 別の PR と確認がすべて同じ。その PR だけの確認を宣言ファイルで足す。例外は障害の修正 PR（`resilience/README.md`）: メンバーが PR より前に書いた障害の Issue の 2 行目 `<!-- factory-repairs prs=… -->` が名指しする PR が全て同じリリースにあり、確認がそれらに含まれるときは、同じ確認のまま進む |
| `belong to no merged pull request` | PR を通さずに `app/` が変更された。自動では本番に出さない |
| `CI on ...` | 対象の PR の `factory-ci` が success でない |
| `#N failed` / `expected text not found` | dev の表示が完了条件（または宣言）と違う。直す PR がマージされると次の回で進む |
| `dev changed during the verification` | 検証中に dev が別の版になった。次の定期実行がやり直す |
| `NOT behind Cloudflare Access` | サイトが公開されている。Access の対象ホスト2つを直す。配備ごとの URL で出た場合は、その配備を Pages の画面から削除する |
| `must be different` | dev と本番の variables が同じものを指している |
| `a release was requested but is not possible yet` | 宣言のあるアプリなのに `GOV_*` の設定が足りない。表示された名前を Environment に設定する（#51）。何も配備されていない |
| `GOV_API_URL of ... must be` / `is not the address wrangler reported` | `GOV_API_URL` が、その Worker の `workers.dev` の URL ではない。トークンは送られていない |
| `is not healthy` / `does not report this commit` / `D1 schema` | 配備した Worker が健全でない。`agent_tokens` は Worker 側のシークレット未設定、`database` は D1 の binding かマイグレーション |
| `the API smoke client failed` | `smoke.mjs` が失敗。ログの `SMOKE_RESULT` の直前を見る。Worker 側と Environment 側のトークンの不一致が多い |
| `different Worker, URL and D1 database than dev` | 本番の `GOV_*` が dev と同じものを指している。本番の D1 には何も適用されていない |
| `its issue selected the government API` / `asks the government API for` | 要求は API を選んでいるのに、宣言がない・手続きが違う。静的な画面では代用しない。生成し直す PR がマージされると進む |
| `gov_api/ is not part of this commit` | 宣言はあるがランタイムがない。`gov_api/` を含む `main` で実行する |
| wrangler の失敗 | その Environment のトークン、`CLOUDFLARE_ACCOUNT_ID`、プロジェクト名を確認 |

本番を前の版へ戻すときは Pages の画面でロールバックする。

## ローカルでの確認

```sh
python3 -m unittest discover -s deploy/tests -p 'test_*.py'
python3 deploy/release.py plan --event schedule --app app  # 未設定なら waiting
```

テストは架空の値と模擬の環境だけを使い、Cloudflare にも GitHub にも接続しない。`test_api_release.py` は、リリースが作った束から `gov_api/worker.mjs` を Node で起動し、環境ごとの SQLite を D1 の代わりにして、束の中の `smoke.mjs` を実際に走らせる（Node が必要）。

## Factory dashboard（gov/demo）の Pages 配備

`app/` とは別の Cloudflare Pages プロジェクトに、静的な **Gov factory ダッシュボード**（`gov/demo/`）だけを配備する。workflow は `.github/workflows/release-factory.yml`。`main` で `pr-checks` が成功したあと、同じコミットがそのまま配備される（`app/` の dev→本番パイプラインとは無関係）。

| きっかけ | 動き |
|---|---|
| `main` の CI（`pr-checks`）が成功 | `gov/demo` をステージして専用プロジェクトへ Direct Upload |
| Actions の `release-factory` を手動実行 | 同じ処理を今すぐ行う |

ステージ時は `.html` / `.js` / `.json` / `.jsonl` / 画像などの静的ファイルだけをコピーする。同フォルダ内の `.py` や `.md`、提出前用の開発メモ類は含めない。サイトのルートは `index.html`（`dashboard.html` へ誘導）。

### 設定（公開サイト）

行政アプリ（`release.yml`）と違い、**ログイン不要の公開サイト**として配備する。Cloudflare Access は使わない。配備後に `/` と `/dashboard.html` が **認証なしで HTTP 200** になることを確認する。

| 種類 | 名前 | 既定値 / 説明 |
|---|---|---|
| variable | `CLOUDFLARE_ACCOUNT_ID` | `release` と同じ（未設定なら `waiting`） |
| variable（任意） | `FACTORY_DEMO_PAGES_PROJECT` | 既定 `clearpath-factory` |
| variable（任意） | `FACTORY_DEMO_URL` | 既定 `https://clearpath-factory.pages.dev` |
| secret | `CLOUDFLARE_API_TOKEN` | **production** Environment（`release` と同じトークンで可） |

`FACTORY_DEMO_*` を省略してもマージ後に配備が走る（プロジェクト未作成時は workflow が `wrangler pages project create` を試みる）。ステージ成果物に `.py` や開発用共有フォルダ、トークン文字列が含まれていないことも自動で検査する。
