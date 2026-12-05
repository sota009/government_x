# factory_portal — 公開用の静的ポータル（要求フォームとダッシュボード）

静的ファイルだけで動く入口です。サーバ、トークン、ローカルの受付（`intake/`）には依存しません。
生成アプリ（`app/`）とは別物で、`app/` の内容は一切含みません。

| パス | 内容 |
| --- | --- |
| `/` | 要求フォーム（必須の「アプリへの要求」1欄と送信ボタン。任意の「使う機能」は折りたたみ） |
| `/dashboard/` | `gov/demo/dashboard.html` と、それが実行時に読む JS・データ（無変更のコピー） |

## ビルド

```bash
python3 -m factory_portal build --out OUTPUT_DIRECTORY
```

- `OUTPUT_DIRECTORY` は新規または空のディレクトリを指定します（既存の内容は消しません。空でなければ失敗します）。
- 出力するのは `factory_portal/build.py` の `ASSETS` に列挙したファイルと、生成する `static/config.js` だけです。
  ワイルドカードでは集めません。`app/`、テスト、状態ファイル、資格情報は対象外です。
- `.github/ISSUE_TEMPLATE/app-request.yml` がツリーにあれば、欄の id `request` があることを確かめます（無ければ失敗）。
  テンプレート自体が無いときは警告だけ出します。`--require-issue-form` を付けると、その場合も失敗にします。

手元で確かめる例（どの静的サーバでも同じです）:

```bash
python3 -m factory_portal build --out /tmp/factory-portal
python3 -m http.server 8080 --bind 127.0.0.1 --directory /tmp/factory-portal
```

## フォームの動作

「GitHubで送信」は、GitHub 公式の Issue フォームを、要求を入力済みの状態で開きます。

```
https://github.com/sota009/government_x/issues/new?template=app-request.yml&request=<要求>
```

- Issue を作るのは利用者本人の GitHub セッションです。ポータルは何も投稿せず、API も呼びません。
- 要求の本文は加工しません。capabilities を選んだときだけ、カタログ（`/capabilities/catalog.json`）にある id を
  最終行に `Capabilities: id1,id2` として足します。選ばなければ行は付きません。
- 入力は端末の `localStorage` に下書きとして残ります（送信後も消しません）。
- 下書きに「使う機能」の選択があるときは、カタログを読み込むまで送信ボタンを止めます。4秒で読めなければ、
  選択なしで送信されることを表示し、再試行できます（下書きの選択は残します）。
- URL が長すぎるときは、切り詰めずに「要求をコピー」と「GitHubのフォームを開く」を出します。
  上限は 6500 文字で、未ログイン時に経由する `github.com/login?return_to=…`（URL がもう一度エンコードされる）の長さで判定します。
  目安は日本語で約 400 文字、英数字なら上限の 4000 文字まで自動入力できます。

## テスト

```bash
python3 -m unittest discover -s factory_portal/tests -t .
```

フォームのスクリプトは Node 上でスタブの DOM を使って実行します（ブラウザも GitHub への通信も使いません）。
Node が無い環境ではその分だけスキップされます。

## ダッシュボードのスナップショット（`dashboard_data.js`）

`/dashboard/` が表示する根拠を、閲覧者のブラウザではなく収集側が GitHub から読み、読み取り専用の JSON として置きます。
状態の判定は持ちません。画面と同じ `static/dashboard.js` の `createTracker` を Node から動かし、その状態（`known`）をそのまま保存します。

| ファイル | 内容 |
| --- | --- |
| `index.json` | `{version: 1, repo, generatedAt, refreshSeconds, requests}`（`requests` は `target:app` の Issue。最大 20 件） |
| `issue-<n>.json` | `{version: 1, repo, issue, generatedAt, known}` |

- `generatedAt` は書き込んだ時刻（エポックミリ秒）。`known` の各項目は、それを読んだ時刻 `at` を持ちます。
- 読めなかった回は、前回のファイルを時刻ごと残します（一覧を読めなければ何も書き換えません）。新しく読めた事実が無い Issue も書き換えません。
- Issue や PR の本文は保存しません。文字列・配列・深さに上限を掛け、`https://github.com/sota009/government_x/` 以外への URL は空にします。
  トークンの形をした文字列を含むファイルは書きません（`verify` も拒否します）。
- トークン（`GITHUB_TOKEN` または `GH_TOKEN`。無くても動きます）は `api.github.com` への GET にだけ付け、どこにも書きません。
  ブラウザにトークンを入力させる経路はありません。

```bash
# 1 回だけ収集する（対象は公開リポジトリの target:app の Issue）
node factory_portal/dashboard_data.js collect --out OUTPUT_DIRECTORY/dashboard-data
# 手元のプレビューを更新し続ける（60 秒ごと。--issue で対象を絞れます）
node factory_portal/dashboard_data.js collect --out OUTPUT_DIRECTORY/dashboard-data --every 60 [--issue 68]
# ディレクトリが収集側の書くファイルだけでできていることを確かめる
node factory_portal/dashboard_data.js verify OUTPUT_DIRECTORY/dashboard-data
```

`OUTPUT_DIRECTORY` は `python3 -m factory_portal build --out` の出力先です。配信中の静的サーバは止めずに、ファイルだけが入れ替わります。

公開ポータルでは `.github/workflows/dashboard-data.yml` が同じ収集を main のコードで実行し、公開ブランチ `dashboard-data` に置きます
（Issue の作成・編集・コメント、`pr-checks` と `release` の開始・完了、main への push、15 分ごと）。画面は次の URL から読みます。

```
https://raw.githubusercontent.com/sota009/government_x/dashboard-data/index.json
https://raw.githubusercontent.com/sota009/government_x/dashboard-data/issue-<n>.json
```

サイトの配備（`factory-portal.yml`）とは別のワークフローで、Cloudflare の設定は使いません。PR のコードは実行せず、
書き込み権限（`contents: write`）は、検証済みの JSON をブランチに置くジョブだけが持ちます。
`static/dashboard.js` が main に無い間は、何も公開せず「waiting」で終わります。
