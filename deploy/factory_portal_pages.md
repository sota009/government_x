# ファクトリーポータルの配備（Cloudflare Pages、チーム限定）

ファクトリーの要求フォーム（`/`）とダッシュボード（`/dashboard/`）を、専用の Cloudflare Pages 2環境に配備する。
workflow は `.github/workflows/factory-portal.yml`、判定は `deploy/factory_portal_pages.py`（標準ライブラリのみ）。
配備するものは `python3 -m factory_portal build --out <出力先> --require-issue-form` の出力だけ。

行政アプリのリリース（`release.yml`、[README.md](README.md)）とは別系統で、互いに影響しない。

| | ポータル（この文書） | 行政アプリ |
|---|---|---|
| workflow / 同時実行グループ | `factory-portal` | `release` |
| GitHub Environment | `factory-dev`、`factory-production` | `dev`、`production` |
| Pages プロジェクト | `government-x-factory-dev`、`government-x-factory-prod` | `DEV_PAGES_PROJECT`、`PROD_PAGES_PROJECT` |
| サイトが返す版のファイル | `/factory-portal-version.json` | `/demo-version.json` |

行政アプリのリリースは Environment `production` の配備記録だけを基準にする。
ポータルの配備記録は `factory-production` に残るため、アプリのリリースの基準にも対象にもならない。

## きっかけと流れ

人の操作、承認、ボタンは要らない。

| きっかけ | 動き |
|---|---|
| `main` の CI（`pr-checks`）が成功 | 下の流れを実行 |
| 30分ごとの定期実行（毎時7分・37分） | 同じ処理。失敗した回のやり直しと、あとから設定が揃った場合の拾い上げを兼ねる |
| Actions の `factory-portal` を手動実行（入力なし） | 同じ処理を今すぐ行う。設定が足りないときは緑で待たずにエラーにする |

1. **plan**：候補は実行時点の `main` の先頭コミット。`factory-ci` が success のときだけ進む。
2. **settings**：`factory-dev` と `factory-production` の設定を両方確認する。配備記録は作らない。
3. **build**：ポータルを1回だけ組み立てる（秘密の値は渡さない）。以降のジョブはこの成果物だけを使う。
4. **factory-dev**：配備し、サイトが返す内容を成果物と照合する。
5. **factory-production**：dev の照合結果が同じ SHA・同じ成果物のものであるときだけ、同じ成果物を配備し、もう一度照合する。

照合の内容：

- `/factory-portal-version.json` が候補の SHA と成果物のダイジェストに一致する（照合の前後で確認）。
- `/` と `/dashboard/` が 200 で、成果物の `index.html`、`dashboard/index.html` と1バイトも違わない。
- 成果物の全ファイル（CSS、JS、JSON など、画面が読み込むもの全部）が、成果物と1バイトも違わない。

組み立ての時点で次も確認する。画面の文言は見ない。

- `/` に `<form>`、入力できる `<textarea>`、送信ボタン、`/dashboard/` へのリンクがある。
- HTML が読み込む自サイトの script、stylesheet、画像、iframe が成果物に含まれている。
- Pages の制御ファイル（`_worker.js`、`_headers`、`_redirects`、`_routes.json`、`functions/`）、ドットファイル、シンボリックリンク、2MB を超えるファイルがない。

本番がすでに同じ SHA・同じ成果物を返しているときは、build のあと何も配備せずに終わる。
dev や本番がすでにその成果物を返しているときは、アップロードせず照合だけ行う。
同じきっかけを何度受け取っても配備は増えない。実行は1本ずつ順に動く。

何も配備せずに緑で終わる場合：

- `waiting`：下の設定がまだない、`factory_portal/` か `.github/ISSUE_TEMPLATE/app-request.yml` がまだ `main` にない。
- `skipped`：CI が成功した `main` の先頭でない。

## 管理者（sota）が行う設定

このリポジトリからは Cloudflare の作成・変更を行わない。次が揃うまで、Cloudflare には何も送らない。

### Cloudflare

1. Direct Upload の Pages プロジェクトを2つ作る：`government-x-factory-dev` と `government-x-factory-prod`（production ブランチはどちらも `main`）。
2. Access で、それぞれ `<プロジェクト名>.pages.dev` と `*.<プロジェクト名>.pages.dev` をチームメンバーだけに限定する。
3. 環境ごとに Access サービストークンを作り、その環境のアプリケーションに Service Auth のポリシーを追加する。
4. 環境ごとに API トークンを作る（権限は Account / Cloudflare Pages / Edit だけ）。

### GitHub

Environment を2つ作る：**`factory-dev`** と **`factory-production`**。承認者（required reviewers）、wait timer、custom deployment protection rule は付けない。
Deployment branches を `main` だけに絞ることを勧める。

| Environment | 種類 | 名前 | 値 |
|---|---|---|---|
| `factory-dev` | variable | `FACTORY_PAGES_PROJECT` | `government-x-factory-dev` |
| `factory-dev` | variable | `FACTORY_PAGES_URL` | `https://government-x-factory-dev.pages.dev` |
| `factory-production` | variable | `FACTORY_PAGES_PROJECT` | `government-x-factory-prod` |
| `factory-production` | variable | `FACTORY_PAGES_URL` | `https://government-x-factory-prod.pages.dev` |
| 両方 | secret | `CLOUDFLARE_API_TOKEN` | その環境の API トークン |
| 両方 | secret | `CF_ACCESS_CLIENT_ID`、`CF_ACCESS_CLIENT_SECRET` | その環境のサービストークン |

リポジトリの variables `CLOUDFLARE_ACCOUNT_ID` と `CF_ACCESS_TEAM_DOMAIN` は既存の値をそのまま使う。

secret を先に、variables を最後に入れる。2つの Environment の variables が揃うまで、自動の実行は緑のまま `waiting` で終わる。
揃ったあとは、次の定期実行（30分以内）が何もしなくても配備を始める。コードの変更は要らない。

値は上の表のとおりでなければならない。既定値や代わりの値は使わない。次の場合は、自動の実行でも何も配備せずに失敗する。

- `FACTORY_PAGES_PROJECT` がその Environment の決まった名前でない、または行政アプリのプロジェクト名（`DEV_PAGES_PROJECT`、`PROD_PAGES_PROJECT`）である
- `FACTORY_PAGES_URL` が `https://<プロジェクト名>.pages.dev` でない（独自ドメイン、別のホスト、もう一方の環境、行政アプリのサイトは不可）
- variables は揃っているのに、3つの secret のどれかがない
- `CLOUDFLARE_ACCOUNT_ID`、`CF_ACCESS_TEAM_DOMAIN` の形式が違う

サービストークンは、上の確認を通ったその環境自身のホストにだけ送る。リダイレクトが別のホストを指していたら追わない。
プロジェクト名を変える場合は `deploy/factory_portal_pages.py` の `EXPECTED_PROJECT` を PR で変える。

### 完了の確認

1. 設定前：`factory-portal` の実行が緑で、Summary に waiting と理由が出る。
2. 未ログインのブラウザで2つの URL がどちらも Access のログイン画面になる。
3. 設定後、次の定期実行で `factory-dev` と `factory-production` が同じ SHA で動き、Summary に照合したページ数とファイル数が出る。

## 失敗したとき

| 表示 | 対処 |
|---|---|
| `must be 'government-x-factory-...'` / `must be https://...pages.dev` | その Environment の variables を上の表の値に直す |
| `application release` / `application's site` | 行政アプリのプロジェクトやサイトを指している。ポータル専用の値に直す |
| `secrets not set on the ... environment` | その Environment の secret を入れる |
| `NOT behind Cloudflare Access` | サイトが公開されている。Access の対象ホスト2つを直す |
| `does not serve ...` / `HTTP 302 ...` | サービストークンが Access のポリシーで許可されているか確認する |
| `content at ... differs from the built file` | サイトが成果物と違う内容を返している。次の定期実行がやり直す。続く場合は Pages の配備を確認する |
| `the built portal is not deployable` | `factory_portal` の出力が上の確認を満たさない。直す PR をマージすると次の回で進む |
| `python3 -m factory_portal build failed` | 組み立ての失敗。表示された理由を直す |
| wrangler の失敗 | その Environment のトークン、`CLOUDFLARE_ACCOUNT_ID`、プロジェクトの有無を確認 |

dev の照合が失敗した回は、本番に触れない。
本番を前の版へ戻すときは、`main` を戻す PR をマージする。Pages の画面でロールバックしても、次の定期実行が `main` の先頭を配備し直す。

## ローカルでの確認

```sh
python3 -m unittest discover -s deploy/tests -p 'test_factory_portal_pages.py'
python3 deploy/factory_portal_pages.py settings --env factory-dev --event schedule  # 未設定なら waiting
```

テストは架空の値と模擬の Pages・Access だけを使い、Cloudflare にも GitHub にも接続しない。
