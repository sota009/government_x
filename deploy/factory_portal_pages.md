# ファクトリーポータルの配備（Cloudflare Pages）

ファクトリーの要求フォーム（`/`）、実データを表示するファクトリーの監視画面（`/dashboard/`）、記録の再生（`/demo/`）を、専用の Cloudflare Pages 2環境に配備する。
開発（`factory-dev`）はチーム限定、本番（`factory-production`）は公開サイト `https://clearpath-factory.pages.dev`。
公開サイトに書き込むのはこの workflow だけで、開発で照合した成果物と同じものだけを送る。
workflow は `.github/workflows/factory-portal.yml`、判定は `deploy/factory_portal_pages.py`（標準ライブラリのみ）。
配備するものは `python3 -m factory_portal build --out <出力先> --require-issue-form` の出力だけ。

行政アプリのリリース（`release.yml`、[README.md](README.md)）とは別系統で、互いに影響しない。

| | ポータル（この文書） | 行政アプリ |
|---|---|---|
| workflow / 同時実行グループ | `factory-portal` | `release` |
| GitHub Environment | `factory-dev`、`factory-production` | `dev`、`production` |
| Pages プロジェクト | `government-x-factory-dev`、`clearpath-factory` | `DEV_PAGES_PROJECT`、`PROD_PAGES_PROJECT` |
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
4. **factory-dev**：監視画面が読む実データを読めることを確かめてから配備し、サイトが返す内容を成果物と照合する（Access のサービストークンで読む）。
5. **factory-production**：dev の照合結果が同じ SHA・同じ成果物・同じデータの読み取り元のものであるときだけ、実データをもう一度読み、同じ成果物を配備し、もう一度照合する（認証情報を何も付けずに読む）。

照合の内容：

- `/factory-portal-version.json` が候補の SHA と成果物のダイジェストに一致する（照合の前後で確認）。
- `/`、`/dashboard/`、`/demo/` が 200 で、成果物の `index.html`、`dashboard/index.html`、`demo/index.html` と1バイトも違わない。
- 成果物の全ファイル（CSS、JS、JSON など、画面が読み込むもの全部）が、成果物と1バイトも違わない。
- 共有されているアドレス `/dashboard`、`/dashboard?issue=68`、`/dashboard/?issue=68` が、同じホストの中のリダイレクトだけで `/dashboard/` に着き、クエリが変わらず、成果物の `dashboard/index.html` と1バイトも違わない。Issue 番号は例で、静的サイトなのでどの番号でも同じ経路になる。

配備の前に、監視画面が読むスナップショットを認証情報なしで読む。`index.json` に実際の要求が1件以上あり（Run を選べる）、先頭の要求の `issue-<番号>.json` を読める（選んだ Run を表示できる）ときだけ配備する。読めないときは何もアップロードしない。

ブラウザで画面を動かす確認はここに含まない。画面に出た内容と Issue の照合は、配備後に人が行う。

次はどれも失敗として扱う：別のホストへのリダイレクト、Access のログイン画面、クエリが落ちるリダイレクト、404 のページ、記録の再生（`/demo/`）や古い `/dashboard.html` が代わりに返ること。

組み立ての時点で次も確認する。画面の文言は見ない。

- `/` に `<form>`、入力できる `<textarea>`、送信ボタン、`/dashboard/` へのリンクがある。
- `/dashboard/` が、実データにつないだファクトリーの監視画面である。次の全部を満たさない成果物は配備しない（自動の実行は `waiting` で終わる）。
  - 監視画面の部品がある：サイドバー `#appRail`、ステージ `#factoryStages`、検査パネル `#gateList`、Run の一覧 `#runList`。
  - `<meta name="factory-dashboard-source" content="live">` がある。`/demo/` 以下のページにはない。
  - 実データを読む `/static/dashboard.js` を読み込む。
  - `/demo/` 以下のどのページとも同じ内容でない。
- `static/config.js` の `dataUrls` が、このリポジトリのスナップショット `https://raw.githubusercontent.com/<リポジトリ>/<ブランチ>/` をちょうど1つ指す。
- `/demo/` がある。
- どのファイルにも認証情報（秘密鍵、GitHub のトークン、`CLOUDFLARE_API_TOKEN`、`CF_ACCESS_CLIENT_SECRET` という名前）が含まれていない。
- HTML が読み込む自サイトの script、stylesheet、画像、iframe が成果物に含まれている。`<base href>` があるページは、ブラウザと同じく最初の `<base>` より後の参照をその場所から解決する。`<base>` に書けるのは自サイトのパスだけで、スキーム付き、`//` で始まるもの、バックスラッシュや制御文字を含むものは配備しない。同じ形の参照は自サイトのファイルとして数えない。
- Pages の制御ファイル（`_worker.js`、`_headers`、`_redirects`、`_routes.json`、`functions/`）、ドットファイル、シンボリックリンク、2MB を超えるファイルがない。

本番がすでに同じ SHA・同じ成果物を返しているときは、build のあと何も配備せずに終わる。
dev や本番がすでにその成果物を返しているときは、アップロードせず照合だけ行う。
同じきっかけを何度受け取っても配備は増えない。実行は1本ずつ順に動く。

何も配備せずに緑で終わる場合：

- `waiting`：下の設定がまだない、`factory_portal/`、`factory_portal/static/dashboard.js`、`.github/ISSUE_TEMPLATE/app-request.yml` のどれかがまだ `main` にない、または `/dashboard/` がまだ実データにつないだ監視画面でない。Summary に、足りない値と入れるべき値、足りない部品が出る。

`waiting` の間は公開サイトに何も送らない。公開サイトは最後に配備された内容のままになる。
- `skipped`：CI が成功した `main` の先頭でない。

## 管理者（sota）が行う設定

このリポジトリからは Cloudflare の作成・変更を行わない。次が揃うまで、Cloudflare には何も送らない。

### Cloudflare

1. 開発用に Direct Upload の Pages プロジェクト `government-x-factory-dev` を用意する（production ブランチは `main`）。本番は既存の `clearpath-factory` をそのまま使う。新しい本番プロジェクトは要らない。
2. Access で、`government-x-factory-dev.pages.dev` と `*.government-x-factory-dev.pages.dev` をチームメンバーだけに限定する。`clearpath-factory` には Access を付けない（公開のまま）。
3. 開発用の Access サービストークンを作り、開発のアプリケーションに Service Auth のポリシーを追加する。
4. 環境ごとに API トークンを用意する（権限は Account / Cloudflare Pages / Edit だけ）。

### GitHub

Environment を2つ作る：**`factory-dev`** と **`factory-production`**。承認者（required reviewers）、wait timer、custom deployment protection rule は付けない。
Deployment branches を `main` だけに絞ることを勧める。

| Environment | 種類 | 名前 | 値 |
|---|---|---|---|
| `factory-dev` | variable | `FACTORY_PAGES_PROJECT` | `government-x-factory-dev` |
| `factory-dev` | variable | `FACTORY_PAGES_URL` | `https://government-x-factory-dev.pages.dev` |
| `factory-production` | variable | `FACTORY_PAGES_PROJECT` | `clearpath-factory` |
| `factory-production` | variable | `FACTORY_PAGES_URL` | `https://clearpath-factory.pages.dev` |
| 両方 | secret | `CLOUDFLARE_API_TOKEN` | その環境の API トークン |
| `factory-dev` だけ | secret | `CF_ACCESS_CLIENT_ID`、`CF_ACCESS_CLIENT_SECRET` | 開発のサービストークン |

`factory-production` にサービストークンは要らない。入っていても送らない。

リポジトリの variables `CLOUDFLARE_ACCOUNT_ID` と `CF_ACCESS_TEAM_DOMAIN` は既存の値をそのまま使う。

secret を先に、variables を最後に入れる。2つの Environment の variables が揃うまで、自動の実行は緑のまま `waiting` で終わる。
揃ったあとは、次の定期実行（30分以内）が何もしなくても配備を始める。コードの変更は要らない。

値は上の表のとおりでなければならない。既定値や代わりの値は使わない。次の場合は、自動の実行でも何も配備せずに失敗する。

- `FACTORY_PAGES_PROJECT` がその Environment の決まった名前でない、または行政アプリのプロジェクト名（`DEV_PAGES_PROJECT`、`PROD_PAGES_PROJECT`）である
- `FACTORY_PAGES_URL` が `https://<プロジェクト名>.pages.dev` でない（独自ドメイン、別のホスト、もう一方の環境、行政アプリのサイトは不可）
- variables は揃っているのに、その Environment に必要な secret のどれかがない
- `factory-dev` がログインなしで開ける、または `clearpath-factory` がログイン画面や別のホストへ送る
- `CLOUDFLARE_ACCOUNT_ID`、`CF_ACCESS_TEAM_DOMAIN` の形式が違う

サービストークンは、上の確認を通った開発環境自身のホストにだけ送る。リダイレクトが別のホストを指していたら追わない。
プロジェクト名を変える場合は `deploy/factory_portal_pages.py` の `EXPECTED_PROJECT` を PR で変える。

### 完了の確認

1. 設定前：`factory-portal` の実行が緑で、Summary に waiting と理由が出る。
2. 未ログインのブラウザで、開発の URL は Access のログイン画面になり、`https://clearpath-factory.pages.dev` はそのまま開く。
3. 設定後、次の定期実行で `factory-dev` と `factory-production` が同じ SHA で動き、Summary に照合したページ数、ファイル数、共有アドレスが出る。
4. `https://clearpath-factory.pages.dev/dashboard` と `/dashboard/?issue=<番号>` が、これまでと同じ監視画面に実際の要求を表示し、Run を選べる。`/demo/` で記録の再生を開ける。

## 失敗したとき

| 表示 | 対処 |
|---|---|
| `must be 'government-x-factory-...'` / `must be https://...pages.dev` | その Environment の variables を上の表の値に直す |
| `application release` / `application's site` | 行政アプリのプロジェクトやサイトを指している。ポータル専用の値に直す |
| `secrets not set on the ... environment` | その Environment の secret を入れる |
| `NOT behind Cloudflare Access` | 開発のサイトが公開されている。Access の対象ホスト2つを直す |
| `sends visitors to the login of Cloudflare Access` / `another host` | 公開サイトがログイン画面や別のホストへ送っている。`clearpath-factory` の Access やリダイレクトの設定を外す |
| `does not serve ...` / `HTTP 302 ...` | 開発のサービストークンが Access のポリシーで許可されているか確認する |
| `/dashboard...: answered at ...` / `another address on the site` | 共有アドレスが `/dashboard/` に着かない、またはクエリが落ちる。Pages のリダイレクト設定を確認する |
| `is not the factory monitor` / `does not declare <meta ...>` / `recorded page of /demo/` | `/dashboard/` が実データにつないだ監視画面でない。`factory_portal` の画面と組み立てを直す |
| `the real data of the monitor cannot be read` | スナップショット（`dashboard-data` workflow とブランチ）を確認する。読めるようになれば次の定期実行で進む |
| `may read snapshots only from` / `another repository` | `static/config.js` の読み取り元がこのリポジトリのスナップショットでない |
| `contains a credential` | 成果物に認証情報が入っている。そのファイルを直す |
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
