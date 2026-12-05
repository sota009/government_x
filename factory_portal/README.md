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
