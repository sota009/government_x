# factory_portal — 公開用の静的ポータル（要求フォームと進捗ダッシュボード）

静的ファイルだけで動く入口です。サーバ、トークン、ローカルの受付（`intake/`）には依存しません。
生成アプリ（`app/`）とは別物で、`app/` の内容は一切含みません。

| パス | 内容 |
| --- | --- |
| `/` | 要求フォーム（必須の「App request」1欄と送信ボタン。任意の「Capabilities」は折りたたみ。文言は英語） |
| `/dashboard/` | ファクトリーのモニター（`gov/demo/dashboard.html` の画面そのもの）に、実際のアプリ要求（`target:app` の Issue）を表示する。`/dashboard/?issue=57` はその要求を選んだ状態（共有できる URL） |
| `/dashboard/detail/?issue=57` | 同じ要求の根拠を文章で並べたページ（モニターの「evidence」から開く） |
| `/demo/` | デモ。`gov/demo/dashboard.html`（記録したサンプルの再生）を「デモ」と表示した枠の中に出す |
| `/demo/replay/` | 上の枠の中身。`gov/demo/` の HTML と、それが実行時に読む JS・データの無変更のコピー |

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

「Submit on GitHub」は、GitHub 公式の Issue フォームを、要求を入力済みの状態で開きます。

```
https://github.com/sota009/government_x/issues/new?template=app-request.yml&request=<要求>
```

- Issue を作るのは利用者本人の GitHub セッションです。フォームは何も投稿せず、API も呼びません。
- 要求の本文は加工しません。capabilities を選んだときだけ、カタログ（`/capabilities/catalog.json`）にある id を
  最終行に `Capabilities: id1,id2` として足します。選ばなければ行は付きません。
- 入力は端末の `localStorage` に下書きとして残ります（送信後も消しません）。
- 下書きに「Capabilities」の選択があるときは、カタログを読み込むまで送信ボタンを止めます。4秒で読めなければ、
  選択なしで送信されることを表示し、再試行できます（下書きの選択は残します）。
- URL が長すぎるときは、切り詰めずに「要求をコピー」と「GitHubのフォームを開く」を出します。
  上限は 6500 文字で、未ログイン時に経由する `github.com/login?return_to=…`（URL がもう一度エンコードされる）の長さで判定します。
  目安は日本語で約 400 文字、英数字なら上限の 4000 文字まで自動入力できます。

## モニター（`/dashboard/`）

画面は `gov/demo/dashboard.html` です。`build.py` の `monitor_page()` が、マークアップとスタイルを変えずに
3 点だけ手を入れて `/dashboard/index.html` にします: 埋め込みのサンプルログを空にする、`static/config.js`・
`static/dashboard.js`・`static/monitor.js` を読み込む、目印の `<meta name="factory-dashboard-source" content="live">`
と、読み込み前にサンプルの文言が出る箇所を隠すスタイルを足す。`gov/demo/` の JS と起動時に読む参照データは
`/dashboard/` の下に無変更で置き、記録したログ（`*.jsonl`）は置きません。

`static/monitor.js` は `gov/demo/dashboard-app.js` のあとに動き、サンプルの入力を実データに置き換えます。

| 画面 | 表示するもの |
|---|---|
| Runs | `target:app` の Issue の一覧。選ぶと `?issue=<番号>` になる。表示中は一覧を読み直す（2 分〜、失敗時は間隔を延ばす） |
| 上部の帯・工程 | ブランチと PR、CI（`factory-ci`）と独立レビュー、現在の位置。工程は下の 7 段階で、担当（GitHub のアカウント）と GitHub の記録時刻、根拠へのリンク |
| Work board・Task board・Agent logs・再生 | 確認できた事実だけをイベントにしたもの。まだ起きていないこと、読めなかったことはカードにも行にもならない |
| Deployed apps | 選んだ要求の dev / production ジョブ。Health・Incidents・Uptime は `not measured` |
| 検査 9 項目・Compliance matrix・Citizen journey・Consent ledger | ファクトリーが計測していないので `not measured`（サンプルの値は出さない） |
| App settings file・capabilities | 実装 PR のコミットにある `app/gov-manifest.json`・`app/service.json` と、仕様に記録された選択 |

`gov/demo/` が関数や要素の名前を変えたら `tests/test_monitor.py` が失敗します（`monitor.js` の `HOOKS`）。
コマンドパレットと「Explain」はサンプルの実行と説明文しか持たないため、この画面では出しません。
データの読み方・段階の判定・上限時の動作は、下の `static/dashboard.js` と共通です。

## 根拠のページ（`/dashboard/detail/?issue=<番号>`）と段階の判定

閲覧者のブラウザが、公開リポジトリの GitHub REST API（`api.github.com`）と、コミットを指定したファイル
（`raw.githubusercontent.com`）を **ログインなし・GET だけ**で読みます。トークン、Cloudflare の追加設定、
サーバ側の処理、書き込みはありません。画面に出すのは選んだ Issue 1 件のことだけです。

段階を「確認済み」にするのは、リポジトリに次の記録があるときだけです（`o-shina` は `build.py` の `OPERATOR`）。

| 段階 | 確認済みにする根拠 |
| --- | --- |
| 受付 | ラベル `target:app` の Issue がある |
| 仕様化 | `o-shina` の受付記録コメント（`factory-form-accepted`）があり、その指紋が現在の本文と一致する。フォーム以前の Issue は `o-shina` が作成した仕様の形 |
| 実装PR | ブランチ `factory/issue-<番号>` から `o-shina` が出した、runner の目印つきの PR |
| 独立レビューとCI | PR の最新コミットに対する check run `factory-ci` の成功と、同じコミットへの `o-shina` の `factory-review: approved` |
| マージ | その PR が `main` にマージされている（マージコミット） |
| 開発検証 | `release.yml` の実行のうち、コミットがマージコミットを含むもので、ジョブ `dev` と検証ステップが成功 |
| 本番検証 | 同じ条件で、ジョブ `production` と配備ステップが成功 |

- リリースはまとめて行われるので、マージコミットそのものではなく後続のコミットで実行されます。そのコミットが
  マージコミットを含むことは compare API で確かめます（実例: #42 → PR #45 → `aa3eea4` → 実行 47489375223 / `d70bbaf`）。
- `factory-ci` は `pr-checks` の子ジョブ（`ci-static` など）が終わってから現れます。それまでの間、PR の最新コミットに
  子ジョブがあれば「実行中（GitHub Actions が検査中）」と表示します。子ジョブがすべて成功していても、
  `factory-ci` の成功が出るまで「確認済み」にはしません。
- 実行全体が緑でもジョブが `skipped` なら根拠にしません。マージより前の配備、マージを含まないコミット、
  別のワークフロー・別の環境（`factory-dev` など）の配備も根拠にしません。
- 開発検証の根拠は「マージを含むコミットで dev の配備と検証が成功した」ことです。検証した PR の一覧（`prs`）は
  公開 API からは読めないので、表示もそこまでにとどめています。
- 状態は 6 つです。確認済み／実行中／失敗／待ち（まだ起きていないことを確認できた）／未確認（記録からは
  判断できない）／取得不能（読み取りに失敗した）。読み取りの失敗を「待ち」や「確認済み」にはしません。
- 「この要求の内容」の選択機能は仕様（Issue 本文の `intake-capabilities-v1` の目印）から、行政マニフェスト
  （`app/gov-manifest.json` の `app_name`・`capabilities`・`programs`、一覧にある機能の設定）と住民の手続き
  （`app/service.json` の `procedures` と `workflows.<手続き>.title`）は実装PRの最新コミットにあるファイルから出します。
  ファイルが無ければ「未生成」、読み取りに失敗したら「取得できません」、JSON でなければその旨を表示します。
  サンプルの値で埋めることはありません。マニフェストの機能が仕様の選択と同じかどうかも表示します。

### 更新と GitHub の上限

- 画面を表示している間だけ自動で読み直します。最短 2 分間隔で、残りの回数（応答ヘッダ `X-RateLimit-*`）を
  リセット時刻まで均等に使う間隔に延ばします。本番検証まで確認できたら止めます。「いま更新」でも読み直せます。
- ログインなしの上限は「同じネットワーク（IP アドレス）から 1 時間に 60 回」です。初回は 1 件につき 3〜10 回、
  以後は変わりうるものだけ（2〜3 回）を読みます。Issue の更新時刻が同じならコメントは読み直さず、
  マージ済みの PR・完了したジョブ・コミットを指定したファイルは二度読みません。
- 上限に達したら、その旨とリセット時刻を 1 か所に表示し、時刻を過ぎるまで API には何も送りません
  （別の要求を開いても、再読み込みしても同じです）。時刻を過ぎたら自動で読み直します。Issue・実装PR・
  release の実行一覧への直接リンクは常に表示します。
- 一度読めた内容は、そのあとの読み取りが失敗しても消しません（いつ読み取った内容かを表示）。
  タブを開いている間は再読み込みしても残ります（`sessionStorage`）。
- 会社のネットワークのように多くの人が同じ IP を使う場所では、最初の 1 回から上限に達していることがあります。
  その場合に備えて、ポータル自身が配る読み取り済みデータ（下記）があれば、それを確認時刻つきで表示します。

### 配信済みデータ（任意）: `dashboard-data`

`issue-<番号>.json` と `index.json` を、次の 2 か所（`build.py` の `dataUrls`）から読みます。どちらも無ければ（404）
GitHub だけで動きます。両方あれば、項目ごとに新しい方を使います。

- `/dashboard-data/`（ポータルと同じ配信元。手元での確認用）
- `https://raw.githubusercontent.com/sota009/government_x/dashboard-data/`（公開ブランチ `dashboard-data` の直下。
  公開ポータルが読む場所。API の回数には数えられませんが、GitHub 側のキャッシュで数分遅れることがあります）

画面は GitHub より先にこれを読み、GitHub から読めた項目は新しい方を使います。
GitHub の上限に達している間は、このファイルを約 1 分ごとに読み直します（利用者が更新を押す必要はありません）。
一覧は、10 分以内に作られた `index.json` があれば GitHub を読まずにそれを表示します。

ファイルを作るのは `dashboard_data.js`（下の「ダッシュボードのスナップショット」）で、`build.py` の `ASSETS` には
入っていません。中身の `known` は画面と同じ `static/dashboard.js` の `createTracker` が読み取った項目だけです
（本文やログは入りません）。画面は `version`・`repo`・`issue` と各項目の形を確かめ、リンクは
`https://github.com/<repo>/` で始まるものだけをリンクにします。

### デモ

`gov/demo/` の画面（記録したサンプルの再生）は `/demo/` から開けます。`/demo/` は「デモ」と
「実際の要求の進捗ではありません」を表示する枠で、中身の `/demo/replay/` は `gov/demo/` の無変更のコピーです
（`../capabilities/catalog.json` を読めるよう、カタログを `/demo/capabilities/catalog.json` にも置きます）。
`gov/demo/` に実行時に読むファイルが増えたら `build.py` の `ASSETS` に足します（足し忘れはテストが検出します）。

## テスト

```bash
python3 -m unittest discover -s factory_portal/tests -t .
```

フォームのスクリプトは Node 上でスタブの DOM を使って実行します（ブラウザも GitHub への通信も使いません）。
ダッシュボードは、GitHub の応答と同じ形のデータを与えて Node 上で判定を実行します（`tests/test_dashboard.py`）。
記録の書式は `factory/`・`runner/`・`repair/` の関数で作り、ジョブ名は `.github/workflows/release.yml` と照合するので、
それらが変わるとここで失敗します。Node が無い環境ではその分だけスキップされます。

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
