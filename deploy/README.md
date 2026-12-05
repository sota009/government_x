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
| wrangler の失敗 | その Environment のトークン、`CLOUDFLARE_ACCOUNT_ID`、プロジェクト名を確認 |

本番を前の版へ戻すときは Pages の画面でロールバックする。

## ローカルでの確認

```sh
python3 -m unittest discover -s deploy/tests -p 'test_*.py'
python3 deploy/release.py plan --event schedule --app app  # 未設定なら waiting
```

テストは架空の値と模擬の環境だけを使い、Cloudflare にも GitHub にも接続しない。
