# ファクトリーポータルの配備（Cloudflare Pages）

ファクトリーの要求フォーム（`/`）、実データを表示するファクトリーの監視画面（`/dashboard/`）、記録の再生（`/demo/`）を、公開サイト `https://clearpath-factory.pages.dev` に配備する。
workflow は `.github/workflows/factory-portal.yml`、判定は `deploy/factory_portal_pages.py`（標準ライブラリのみ）。
配備するものは `python3 -m factory_portal build --out <出力先> --require-issue-form` の出力だけ。

## 使うもの

これまで公開サイトの配備に使ってきたものだけを使う。Cloudflare にも GitHub にも、新しく作るもの・設定するものはない。

| | 値 |
|---|---|
| Pages プロジェクト | `clearpath-factory`（コードに固定。変数では変えられない） |
| アカウント | リポジトリの variable `CLOUDFLARE_ACCOUNT_ID` |
| アップロード用トークン | GitHub Environment `production` の secret `CLOUDFLARE_API_TOKEN` |

ジョブは Environment `production` を `deployment: false` で読む。配備記録を残さないので、その記録を基準にする行政アプリのリリース（`release.yml`、[README.md](README.md)）には影響しない。
行政アプリのプロジェクト（`DEV_PAGES_PROJECT`、`PROD_PAGES_PROJECT`）やサイトと同じものを指していたら、何もアップロードせずに失敗する。
公開サイトに書き込むのはこの workflow だけ。

## きっかけと流れ

人の操作、承認、ボタンは要らない。

| きっかけ | 動き |
|---|---|
| `main` の CI（`pr-checks`）が成功 | 下の流れを実行 |
| 30分ごとの定期実行（毎時7分・37分） | 同じ処理。失敗した回のやり直しを兼ねる |
| Actions の `factory-portal` を手動実行（入力なし） | 同じ処理を今すぐ行う。待ちになる条件ではエラーにする |

1. **plan**：候補は実行時点の `main` の先頭コミット。`factory-ci` が success のときだけ進む。
2. **build**：ポータルを1回だけ組み立て、監視画面が読む実データを読む（秘密の値は渡さない）。以降のジョブはこの成果物だけを使う。公開サイトがすでに同じ SHA・同じ成果物を返していれば、ここで終わる。
3. **preview**：成果物を同じプロジェクトのプレビュー用ブランチ `candidate` にアップロードし、そのアップロード固有のアドレス（`https://<8桁>.clearpath-factory.pages.dev`）を認証情報なしで読んで成果物と照合する。
4. **production**：プレビューの照合結果が同じ SHA・同じ成果物・同じデータの読み取り元のものであるときだけ、同じ成果物を `main` ブランチにアップロードし、公開サイトをもう一度照合する。

実行は1本ずつ順に動く（同時実行グループ `factory-portal`）。

### プレビューが公開サイトを書き換えないこと

Pages は、プロジェクトの production ブランチへのアップロードを公開サイトに出し、それ以外のブランチへのアップロードをプレビューにする。
アップロードの前に毎回、Cloudflare の API でプロジェクトの production ブランチを読み、`main` でなければ何もアップロードしない。

### トークンの扱い

- トークンを受け取るのは2つのアップロードの step だけ。送る先は Cloudflare の API（プロジェクトを1回読む）と wrangler だけ。
- 照合の step はトークンなしで動く。トークンがある環境で `verify` を実行するとエラーになる。プレビュー、公開サイト、スナップショットへの要求にはヘッダーを付けない。
- ログ、Summary、照合結果のファイルにトークンとアカウント ID を書かない。

### 照合の内容（プレビューと公開サイトで同じ）

- 監視画面が読むスナップショットを読める：`index.json` に実際の要求が1件以上あり（Run を選べる）、先頭の要求の `issue-<番号>.json` を読める。
- `/factory-portal-version.json` が候補の SHA と成果物のダイジェストに一致する（照合の前後で確認）。
- `/`、`/dashboard/`、`/demo/` が 200 で、成果物と1バイトも違わない。
- 成果物の全ファイルが、成果物と1バイトも違わない。
- 共有されているアドレス `/dashboard`、`/dashboard?issue=68`、`/dashboard/?issue=68` が、同じホストの中のリダイレクトだけで `/dashboard/` に着き、クエリが変わらず、成果物の `dashboard/index.html` と1バイトも違わない。Issue 番号は例。

次はどれも失敗として扱う：別のホストへのリダイレクト、ログイン画面、クエリが落ちるリダイレクト、404 のページ、記録の再生や古い `/dashboard.html` が代わりに返ること。
プレビューがログインなしで読めないときは照合できないので、公開サイトには何も送らない。Access の設定はこの workflow からは変えない。

ブラウザで画面を動かす確認はここに含まない。画面に出た内容と Issue の照合は、配備後に人が行う。

### 組み立ての時点で確認すること（画面の文言は見ない）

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

### 何も配備せずに緑で終わる場合

- `waiting`：`CLOUDFLARE_ACCOUNT_ID` がない、`factory_portal/`、`factory_portal/static/dashboard.js`、`.github/ISSUE_TEMPLATE/app-request.yml` のどれかがまだ `main` にない、`/dashboard/` がまだ実データにつないだ監視画面でない、または実データを読めない。Summary に理由が出る。
- `skipped`：CI が成功した `main` の先頭でない。

## 失敗したとき

| 表示 | 対処 |
|---|---|
| `the production branch of clearpath-factory is ..., not 'main'` | プロジェクトの production ブランチが `main` でない。何もアップロードしていない。sota さんに確認する |
| `the Pages project clearpath-factory could not be read: HTTP ...` | Environment `production` のトークンでこのプロジェクトを読めない。何もアップロードしていない |
| `secret CLOUDFLARE_API_TOKEN is not set on the production environment` | 同上 |
| `sends visitors to the login of Cloudflare Access` / `another host` | プレビューまたは公開サイトがログイン画面や別のホストへ送っている。照合できないので公開サイトには進まない |
| `does not serve ...` | アップロードした内容がまだ返ってこない。次の定期実行がやり直す |
| `content at ... differs from the built file` | サイトが成果物と違う内容を返している。次の定期実行がやり直す |
| `/dashboard...: answered at ...` / `another address on the site` | 共有アドレスが `/dashboard/` に着かない、またはクエリが落ちる |
| `is not the factory monitor` / `does not declare <meta ...>` / `recorded page of /demo/` | `/dashboard/` が実データにつないだ監視画面でない。`factory_portal` の画面と組み立てを直す |
| `the real data of the monitor cannot be read` | スナップショット（`dashboard-data` workflow とブランチ）を確認する |
| `may read snapshots only from` / `another repository` | `static/config.js` の読み取り元がこのリポジトリのスナップショットでない |
| `contains a credential` | 成果物に認証情報が入っている。そのファイルを直す |
| `the built portal is not deployable` / `build failed` | 組み立ての出力が上の確認を満たさない。直す PR をマージすると次の回で進む |
| wrangler の失敗 | トークンの権限とプロジェクトの有無を確認する |

プレビューの照合が失敗した回は、公開サイトに触れない。
公開サイトを前の版へ戻すときは、`main` を戻す PR をマージする。Pages の画面でロールバックしても、次の定期実行が `main` の先頭を配備し直す。

## ローカルでの確認

```sh
python3 -m unittest discover -s deploy/tests -p 'test_factory_portal_pages.py'
```

テストは架空の値と、模擬の Pages・Cloudflare API・スナップショットだけを使い、Cloudflare にも GitHub にも接続しない。
