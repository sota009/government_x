# 開発環境と本番環境への配備（Cloudflare Pages、チーム限定）

`app/`（静的ファイルだけ）を、Cloudflare Pages の **開発環境（dev）** と **本番環境（production）** に配備する。
workflow は `.github/workflows/release.yml`、判定は `deploy/release.py`（標準ライブラリのみ）。

| きっかけ | 行き先 |
|---|---|
| `main` へのマージ（`app/**` の変更） | dev だけ。本番には出ない |
| Actions の `release` を手動実行し、PR 番号を指定 | dev に配備 → 指定した PR を1件ずつ dev で検証 → 全件成功なら同じ SHA・同じ成果物を本番へ |

## リリースのしかた（開発者）

1. リリースしたい PR ごとに、期待する動きを `deploy/release-checks/<PR番号>.json` に書く。

   ```json
   {
     "pr": 15,
     "checks": [
       {"name": "受付時間が表示される", "path": "/", "contains": ["受付時間は9時から17時です。"]}
     ]
   }
   ```

   書けるのは `name`、`path`（サイト内のパス）、`contains`（応答に含まれるはずの文言、1〜10個）、任意の `status`（既定 200）だけ。コマンドは書けない。
   ほかの PR と同じ確認を混ぜてもよいが、その PR だけの確認が1つ以上必要。

   宣言は、対象の PR 番号が決まってから **別の設定 PR** で追加する。ファクトリーが生成する PR は `app/` だけを変更し、修復ループもその範囲で回るので、宣言はそこに入れない。Codex またはリリース担当が、対象 PR の番号を見て宣言を書いた PR を出す（同梱の `15.json` は、PR #15 の宣言をこの形で別の PR から追加したもの）。人が手で書く PR では、同じ PR に宣言を含めてもよい。
   設定 PR は `app/` を変更しないので、`prs` に指定する必要はない。宣言は候補の SHA にあるものを読むので、リリースの前に `main` へマージしておく。
2. 対象の PR と宣言の PR を `main` にマージし、`main` の CI（`factory-ci`）が緑になるのを待つ。
3. Actions → `release` → Run workflow（ブランチは `main`）。`prs` にリリース対象の PR 番号を入れる（例 `15 18`）。
4. 実行の Summary で、PR ごとの検証結果、SHA、URL、本番の配備結果を確認する。

本番が始まらない条件（どれか1つでも）：

- 指定が空、または PR 番号でないものが混ざっている
- PR が `main` にマージされていない、候補の SHA に含まれていない、すでに本番に入っている
- PR の最新の CI、または候補の SHA の CI で `factory-ci`（発行元 `github-actions`）が success でない
- **前回の本番版から候補までの `app/` の変更に、指定していない PR のもの（または PR を通っていないもの）がある**。初回のリリースでは `app/` の履歴すべてが対象
- 確認の宣言がない・形式が違う、dev での確認が1つでも失敗・未実行
- 検証の前後で dev が別の版に変わった、成果物が検証したものと違う

候補は実行開始時点の `main` の SHA で固定する。実行中に `main` が進んでも、配備するのは固定した SHA と、最初に1回だけ作った成果物。
実行は1本ずつ順に動く。待ち行列に入れられるのは1件だけなので、キャンセルされた実行はやり直す。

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
secret を先に、variables を最後に入れる。dev の variables が揃うまで、マージ時の実行は緑のまま「waiting」で終わり、Cloudflare には何も送らない。

### 完了の確認

1. 設定前：`app/` を変更するマージの実行が緑で、Summary に waiting と出る。
2. 未ログインのブラウザで `DEV_URL` と `PROD_URL` がどちらも Access のログイン画面になる。
3. `app/` を変更する PR をマージすると `dev` だけが動き、`production` は skipped になる。
4. `release` を手動実行すると、Summary に候補の SHA、PR ごとの検証表、dev と本番の URL が出て、Deployments に `dev` と `production` の記録が同じ SHA で残る。
5. わざと満たさない PR を指定すると `production` が skipped になる。

## 失敗したとき

| 表示 | 対処 |
|---|---|
| `app changes from pull requests that were not selected: #N` | その PR も `prs` に入れ、確認の宣言を用意する |
| `no behaviour check is declared` | `deploy/release-checks/<PR番号>.json` を追加する設定 PR をマージしてから実行し直す |
| `CI on ...` | 該当コミットの `factory-ci` が success になってから実行し直す |
| `#N failed` / `expected text not found` | dev の表示が宣言と違う。直す PR を出してから実行し直す |
| `dev changed during the verification` | 検証中に dev が別の版になった。実行し直す |
| `NOT behind Cloudflare Access` | サイトが公開されている。Access の対象ホスト2つを直す。配備ごとの URL で出た場合は、その配備を Pages の画面から削除する |
| `must be different` | dev と本番の variables が同じものを指している |
| wrangler の失敗 | その Environment のトークン、`CLOUDFLARE_ACCOUNT_ID`、プロジェクト名を確認 |

本番を前の版へ戻すときは Pages の画面でロールバックする。

## ローカルでの確認

```sh
python3 -m unittest discover -s deploy/tests -p 'test_*.py'
python3 deploy/release.py plan --event push --app app      # 未設定なら waiting
```

テストは架空の値と模擬の環境だけを使い、Cloudflare にも GitHub にも接続しない。
