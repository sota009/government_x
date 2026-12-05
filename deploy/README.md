# デモ環境への配備（Cloudflare Pages、チーム限定）

`main` に検査済みでマージされた `app/` だけを、チームの Cloudflare Pages へ配備する。
workflow は `.github/workflows/deploy-demo.yml`、判定は `deploy/demo_deploy.py`（標準ライブラリのみ）。

## 最短の手順（管理者）

1. Cloudflare：Pages のプロジェクトを Direct Upload で作る（production ブランチ `main`）。
2. Cloudflare：Access のアプリケーションで `<ホスト>` と `*.<ホスト>` をチームメンバーだけに限定する。
3. Cloudflare：API トークンを作る（Account / Cloudflare Pages / Edit だけ、対象アカウント1つ）。
4. GitHub：Environment `demo` を作り、`main` のみに制限し、secret `CLOUDFLARE_API_TOKEN` を入れる。
5. GitHub：リポジトリの variables に `CLOUDFLARE_ACCOUNT_ID` `CF_PAGES_PROJECT` `DEMO_URL` `CF_ACCESS_TEAM_DOMAIN` を入れる。
6. 未ログインのブラウザで `DEMO_URL` がログイン画面になるのを見てから、variable `DEMO_DEPLOY_ENABLED` に `true` を入れる。

これで全部。サービストークンによる内容の自動照合は任意で、なくても配備できる。詳細と完了の確認は下の節。

## 動き

| 段階 | 内容 | 満たさないとき |
|---|---|---|
| 1. 待機の判定 | `app/index.html`、スイッチ `DEMO_DEPLOY_ENABLED`、必須の変数が揃っているか | **緑のまま待機**。Cloudflare には何も送らない |
| 2. マージの確認 | 対象コミットが `main` へのマージ済み PR のマージコミットで、PR の head で必須チェック `factory-ci`（名前と発行元 `github-actions` が一致）が success | 失敗。直接 push、無関係なチェックだけの success、必須チェックの skipped では配備しない |
| 3. 配備物の作成 | `app/` を空のディレクトリへ複製。静的ファイルの拡張子だけを許可 | 失敗。シンボリックリンク、ドットファイル、`_worker.js` `_routes.json` `_headers` `_redirects`、許可外の拡張子は拒否 |
| 4. 配備前の確認 | デモ URL が未ログインでチームの Access ログインへ転送されるか | 失敗。**公開状態のプロジェクトには配備しない** |
| 5. 配備 | `wrangler pages deploy`（版を固定）。既存のプロジェクトを名前で指定。作成はしない | 失敗 |
| 6. 配備後の確認 | デモ URL と配備ごとの URL の両方がチーム限定のままか。サービストークンがあれば配備された SHA も照合 | 失敗 |

配備されるのは `app/` の複製と、SHA だけを書いた `demo-version.json`。リポジトリのほかの場所は送らない。
トリガーは `main` への push（`app/**` の変更）と手動実行だけ。PR からは動かない。

## 管理者（sota）が行う設定

### Cloudflare（対象のチーム所有アカウント）

1. Pages のプロジェクトを Direct Upload で1つ用意する。production ブランチは `main`。
2. Zero Trust の Access で self-hosted のアプリケーションを作り、次の **2つ** のホストを対象にする。
   - `<プロジェクトのホスト>`（例 `xxx.pages.dev`）
   - `*.<プロジェクトのホスト>`（配備ごとの URL。これがないと配備ごとの URL が公開になる）
3. ポリシーはチームメンバーのメールアドレスだけを Allow。
4. API トークンを作る。権限は **Account / Cloudflare Pages / Edit だけ**、対象アカウントはこの1つだけ。期限をハッカソン終了後すぐに設定。
5. 任意：内容の自動照合を使うなら、Access のサービストークンを作り、上のアプリケーションに Service Auth のポリシーを追加する。

### GitHub

Environment **`demo`** を作る（Settings → Environments）。

- Deployment branches and tags：**Selected branches → `main` のみ**
- Environment secrets（Cloudflare の資格情報はここだけに置く。リポジトリの secrets には置かない）

| 種類 | 名前 | 値 | 必須 |
|---|---|---|---|
| Environment secret | `CLOUDFLARE_API_TOKEN` | 上の API トークン | 必須 |
| Environment secret | `CF_ACCESS_CLIENT_ID` | サービストークンの Client ID | 任意 |
| Environment secret | `CF_ACCESS_CLIENT_SECRET` | サービストークンの Client Secret | 任意 |
| Environment variable | `CF_ACCESS_ALLOWED_HOST` | サービストークンを送ってよいホスト（`DEMO_URL` のホストと完全一致。例 `xxx.pages.dev`） | サービストークンを使うなら必須 |

リポジトリの variables（Settings → Secrets and variables → Actions → Variables）。秘密ではない値だけ。

| 名前 | 値 |
|---|---|
| `CLOUDFLARE_ACCOUNT_ID` | 対象アカウントの ID（16進32文字） |
| `CF_PAGES_PROJECT` | Pages のプロジェクト名 |
| `DEMO_URL` | `https://<プロジェクトのホスト>` |
| `CF_ACCESS_TEAM_DOMAIN` | `<team>.cloudflareaccess.com` |
| `DEMO_DEPLOY_ENABLED` | `true`（**最後に入れる**。これが入るまで待機） |

必須チェックの名前は既定で `factory-ci`（通常の CI の job、発行元 `github-actions`）。設定は不要。job 名を変えたときだけ、リポジトリの variable `DEMO_REQUIRED_CHECK` に新しい名前を入れる。

ブランチ保護などリポジトリ側の追加設定は要らない。マージ済み PR であることと `factory-ci` の success は、配備のたびに workflow が自分で照合する。

### 完了の確認

1. 設定前：workflow の実行が緑で、Summary に「waiting」と理由が出る。
2. `DEMO_DEPLOY_ENABLED` を入れる前に、ログインしていないブラウザで `DEMO_URL` を開き、Access のログイン画面になる。
3. `app/` を変更する PR をマージ（または Actions から手動実行）し、`deploy` が緑になる。
4. Summary に Issue → PR → チェック → SHA → URL が並び、`before-deploy` `demo-url` `deployment-url` の3つが「requires team login」。
5. チームのアカウントでログインして `DEMO_URL/demo-version.json` を開き、SHA がマージコミットと一致する（サービストークンを設定した場合は自動で照合）。
6. リポジトリの Deployments に `demo` の記録が SHA つきで残る。

## 失敗したとき

| 表示 | 対処 |
|---|---|
| `NOT behind Cloudflare Access` | サイトが公開されている。Access のアプリケーションの対象ホスト2つを直す。配備ごとの URL で出た場合は、その配備を Pages の画面から削除する |
| `could not confirm Cloudflare Access` | `DEMO_URL` か `CF_ACCESS_TEAM_DOMAIN` の誤り、または Access が未設定 |
| `required check ... did not run` / `not success` | PR の head で `factory-ci` が success になっていない。job 名を変えた場合は `DEMO_REQUIRED_CHECK` を合わせる |
| `is not the merge commit of a merged pull request` | `main` への直接 push。PR 経由でマージし直す |
| `app is not deployable` | 列挙されたファイルを `app/` から除く |
| wrangler の認証やプロジェクトの失敗 | トークンの権限、`CLOUDFLARE_ACCOUNT_ID`、`CF_PAGES_PROJECT` を確認 |

止めるときは `DEMO_DEPLOY_ENABLED` を消す（待機に戻る）。前の版へ戻すときは、Pages の画面でロールバックするか、PR を revert してマージする。

## ローカルでの確認

```sh
python3 -m unittest discover -s deploy/tests -p 'test_*.py'
python3 deploy/demo_deploy.py gate --app app          # 未設定なら waiting
python3 deploy/demo_deploy.py stage --src app --dest /tmp/site --sha <40桁のSHA>
```

テストは架空の値だけを使い、Cloudflare にも GitHub にも接続しない。
