# runner/ — ローカルの Issue → PR ランナー

運用者の Mac で動かす制御プログラムです。運用者が番号で指定した開発 Issue を 1 件だけ引き受け、Claude Code に変更を 1 つ作らせ、検査を通ったものだけを Pull Request にします。

```
Issue を読む → 担当を表示 → claim（原子的）→ 生成（ツールなしの claude -p）
→ 出力の検査と書き込み（app/ のみ）→ ローカル固定テスト → push → PR 作成
```

標準ライブラリだけで動きます（Python 3.9 以上、git、gh、claude）。

## 使い方

リポジトリの直下で実行します。

```bash
# 1. 着手前に、担当と claim の状態を見る（読み取りのみ）
python3 -m runner status --repo sota009/government_x --issue 12

# 2. 実行する。担当などを表示したあと、確認を求めます（--yes で省略）
python3 -m runner run --repo sota009/government_x --issue 12 \
  --git-name "<コミットの名前>" --git-email "<コミットのメール>"

# 3. 異常終了などで claim が残ったときに解除する
python3 -m runner release --repo sota009/government_x --issue 12
```

前提:

- `gh auth login` 済みで、対象リポジトリの Issue・PR・ブランチに書き込めること。GitHub の権限を使うのはこの制御プログラムだけです。
- `claude` にログイン済みであること。
- Issue は自動では選びません。必ず `--issue` で番号を指定します。`--require-label <ラベル>` を付けると、そのラベルがある Issue だけを受け付けます。

主なオプション（`python3 -m runner run --help` で全部出ます）:

| オプション | 意味 |
|---|---|
| `--base main` | PR の向き先。作業はこのブランチの最新から始めます |
| `--model <名前>` | `claude --model` に渡す値 |
| `--extra-instructions <ファイル>` | 運用者が用意した追加の規則を、生成の指示に足す（後述） |
| `--lessons <ファイル>` | 障害から学んだ再発防止（`resilience/`）。既定はその保存先を読む。`none` で無効。生成の指示に規則が足され、PR の前に検査が 1 つ増える |
| `--result-json <パス>` | 結果を JSON で書き出す（標準出力にも同じものが出ます） |
| `--state-dir <ディレクトリ>` | 実行状態の置き場所。既定は `~/.local/state/factory-runner` |
| `--model-output <ファイル>` | claude を呼ばず、保存済みの出力 JSON を使う（実演・検証用） |
| `--offline --issue-file <md> --remote-url <ローカルのリポジトリ>` | GitHub に一切接続しない（実演・検証用） |

終了コード:

| コード | 意味 | そのあとの状態 |
|---|---|---|
| 0 | PR を作成した、またはすでに PR がある | — |
| 2 | 前提を満たさない（Issue の形式、OPEN でない、確認で中止など） | 何も変更していない |
| 3 | ほかの runner または担当者が保持している | 相手のものには触れていない |
| 4 | claim のあとで失敗した（生成、出力の検査、固定テストなど） | claim を解除済み。同じコマンドで再実行できる |
| 5 | push まで済んだが PR を作れなかった | claim を保持。同じコマンドで PR 作成から再開する |

## Issue の形式

本文に、次の 3 つの見出し（`##`）が 1 つずつ必要です。ほかの見出しは無視します。

```markdown
## 達成したいこと
## 仕様・制約
## 完了条件
1. 番号付きの条件
2. …
```

完了条件は番号で扱います（`1.` `1)` `- [ ] 1.`。番号のない箇条書きには続きの番号を振ります）。PR の本文には、条件ごとに「完了条件 N」と Issue へのリンクを並べます。同じ見出しが 2 つある、条件が 1 つもない、といった本文は着手前に断ります。

確認だけなら `python3 -m runner parse-issue <本文の md ファイル>`。

## 行政手続き API の宣言（`app/service.json`）

生成するアプリが行政手続き API（共通ランタイム `gov_api/`）を使うかどうかは、Issue の本文にある機械可読の行だけで決まります。自由記述からは推測しません。

| Issue の行（受付 `intake/` が書く） | 意味 |
|---|---|
| `<!-- intake-capabilities-v1:citizen-agent-mcp -->`（ほかの ID と並んでよい） | API を選択。受付フォーム（#37）の最終行 `Capabilities: citizen-agent-mcp`、または受付が要求文から判定した結果 |
| `<!-- intake-agent-procedures-v1:move-in,childbirth -->` | 要求が求める手続き。あるときは宣言の `procedures` がちょうどこれと一致すること |

- 選択されているとき：モデルへの固定の指示に宣言の書き方を加え、出力に `app/service.json`（version 2：`procedures` と、手続きごとの `workflows`。ID は `move-in` と `childbirth`）がなければ、ローカル固定テストの指摘として失敗にし、PR を作りません（CI 失敗後の修正ループ `repair/` も同じ検査を通します）。形が違う、手続きが足りない・多い場合も同じです。静的な画面だけで要求を満たしたことにはしません。
- 新しく生成する宣言は version 2 に限ります。`workflows` には手続きごとに、アプリが決める名前（`title`）、再利用する住民情報の範囲（`reuse`）、受理後に保存する項目（`persist`）を書きます。書ける範囲と項目は `gov_api/contract.py` の `WORKFLOW_LIMITS` から指示に入れます。手続きの ID を並べただけの version 1 は、生成・修復では指摘になります（以前のアプリが持つ version 1 は、リリースでは引き続き配備できます）。
- 選択されていないとき：`app/service.json` の作成・変更は指摘になります。アプリが自分で API を有効にすることはできません。
- 行が定型でない（行の途中にある、2回ある、未知の ID など）ときは、着手前に Issue の形式エラーで止まります。
- 宣言の形の検証は `gov_api/contract.py` の1か所です。`runner/service_contract.py` はそれを呼び、経路の読み取りとファイルとしての検査（バイト数、UTF-8、通常ファイル）だけを足します。修正ループ（`repair/`）、レビュー担当への入力（`reviewer/`）、CI（`ci/site_check.py`）、リリース（`deploy/release.py`）も同じモジュールを使います。
- API の実装・接続先・トークンは `app/` に書きません。書けるのは従来どおり `app/` の下だけで、配備は `deploy/README.md` のとおりリリースが行います。

## 多重着手を防ぐしくみ

1. Issue の現在の担当・ラベル・完了条件を表示し、運用者に確認する。ほかの人が担当になっていれば、ここで止まる。
2. GitHub 上で自分を担当（assignee）にして、着手を見えるようにする。
3. `factory/issue-<番号>` ブランチを「まだ存在しないときだけ作る」push で作る（`--force-with-lease=<ブランチ>:` を空の期待値で指定）。存在確認と作成がサーバ側で 1 回の操作なので、同時に走っても成功するのは 1 つだけです。これが claim です。
4. 負けた側は何も生成せずに終了コード 3 で終わります。自分で足した担当は、勝った側が別のアカウントなら外します。

claim のブランチは、その実行だけが持つ空のコミットを指します。ブランチの SHA を手元の実行状態と比べることで、自分の claim か他人の claim かを区別します。更新と削除も「その SHA のままなら」という条件付きで行うので、他人の claim を動かすことはありません。

## 失敗と再実行

| 起きたこと | runner がすること | 再実行したとき |
|---|---|---|
| 生成の失敗、危険な出力、固定テストの不合格、変更なし、Ctrl-C | ブランチを消し、足した担当を外し、Issue に理由をコメントする | 最初から claim し直す |
| 強制終了などで後始末ができなかった | — | 同じマシンなら、残った claim を引き継いで生成からやり直す |
| push は済んだが PR 作成に失敗した | claim を保持する | 生成はせず、PR 作成だけを行う |
| すでに PR がある（OPEN またはマージ済み） | — | PR の URL を返すだけで、何も変更しない |
| 別のマシンの claim が残っている | 触れない（終了コード 3） | `release --force-sha <表示された SHA>` で、その SHA のときだけ解除できる |

失敗時の結果 JSON には `phase`（どの段階か）と `findings`（指摘の一覧）が入ります。修復の自動化は、これを入力に使えます。

## 安全上の約束

Issue の文面とモデルの出力は、どちらも信頼できないデータとして扱います。

**モデルに渡さないもの**

- ツール: `claude -p --safe-mode --tools "" --strict-mcp-config --disable-slash-commands --permission-prompts none` で起動します。ファイル操作・シェル・Web・MCP・スキル・フックのどれも使えません。モデルができるのは、構造化出力（ファイルの一覧）を返すことだけです。
- 確認: 起動時に claude が報告するツール一覧を読み、構造化出力用のもの以外が 1 つでもあれば、出力を捨てて失敗にします。
- 作業場所: 空の一時ディレクトリで起動します。リポジトリも作業ツリーも見えません。
- 環境変数: `GH_TOKEN` などは渡しません。渡すのは `PATH`・`HOME`・プロキシ設定と、`ANTHROPIC_` で始まるものなどに限ります。
- Issue の文面は JSON の値としてだけ渡し、指示（システムプロンプト）には入れません。

**ホストが書くもの**

- 書けるのは `app/` の下だけ。ファイル名は半角英小文字・数字・`.` `_` `-`、拡張子は `.html .css .js .json .svg .txt` のみ。`..`、絶対パス、`\`、ドット始まり（`.git` `.github` など）、大文字、非 ASCII は拒否します。件数と大きさにも上限があります。
- 1 件でも違反があれば、何も書かずに全体を捨てます。
- 書き込みはディレクトリを 1 段ずつ「リンクをたどらない」指定で開いて行います。途中や書き込み先がシンボリックリンク、ハードリンク、通常ファイル以外なら拒否します。実行権限は付けません。
- 書いたあとで `app/` 全体を調べ直し、コミット前に「変更が `app/` の中だけで、計画したファイルだけで、通常ファイルだけ」であることを git でも確かめます。

**ホストが実行しないもの**

- 生成されたファイルは読むだけで、実行しません。ビルド、パッケージの導入、生成物に含まれるスクリプトの実行は行いません（`node --check` は構文を解析するだけで、実行しません）。
- git のフックは、すべてのコマンドで無効にしています。作業は毎回新しく作る一時リポジトリで行い、運用者の作業ツリーには触れません。

**GitHub に書く文面**

- コミットメッセージには、Issue やモデル由来の文字列を入れません。
- PR の本文とコメントでは、Issue やモデル由来の文字列をコードとしてだけ表示します。メンション、Issue 参照、`Closes` などのキーワードは働きません。Issue を閉じる指定は、runner が書く先頭の `Closes #<番号>` だけです。

## ローカル固定テスト

Issue によらず同じ検査です。`app/` を読むだけで、合格しないと PR は作りません。

```bash
python3 -m runner check --app app          # 人が読む形
python3 -m runner check --app app --json   # 機械が読む形（終了コード 0 = 合格、1 = 指摘あり）
```

| 検査 | 内容 |
|---|---|
| `entry` | `app/index.html` があり、`app/` の中がすべて通常ファイルである |
| `encoding` | テキストが UTF-8 である |
| `html-structure` | 入口に doctype、`lang`、`charset`、viewport、空でない title がある |
| `html-forbidden` | iframe・object・embed・base、meta refresh、`javascript:` の URL、form の送信先、SVG 内のスクリプトがない |
| `local-refs` | 相対参照の先が `app/` の中に実在する（`/` 始まりと `app/` の外は不可） |
| `no-external-resources` | 外部のスクリプト・CSS・画像を読み込まない。JS と CSS に外部 URL がない |
| `js-forbidden` | eval、new Function、document.write、fetch、XMLHttpRequest、WebSocket、sendBeacon、動的 import、document.cookie を使わない |
| `css-forbidden` | `@import`、`expression()` がない |
| `json-parse` | `.json` が JSON として読める |
| `no-secrets` | トークンや秘密鍵らしい文字列がない |
| `size` | `app/` 全体が 2MB 以下 |
| `js-syntax` | `node` があるときだけ、`node --check` で構文を確かめる |

このあと、push の前に [`ci/gate.py`](../ci/gate.py) の検査も通します。資格情報や実在しそうな個人情報などの公開可否（`ci-site`）と、
候補がこのリポジトリなら GitHub Actions と同じ `ci.checks all` です。決まりは [ci/README.md](../ci/README.md) の「公開の前に実行される検査」にあります。
実行できなかった検査は PR 本文に「未実行」と書き、合格には数えません。

生成するモデルには、上の出力の規則に加えて、[`ci/policy.json`](../ci/policy.json) の `target:app` 向けの共通規約を渡します。

これらは PR を出す前の検査です。PR 上の独立した検査の代わりにはなりません。

## 領域別の指示やゲートとつなぐとき

- 行政向けなど、領域ごとの「実装工程向けの指示」は、ファイルにして `--extra-instructions` で渡します。運用者が用意した信頼できる文面として、生成の指示に足されます（出力の規則のほうが優先です）。
- 生成アプリが出す宣言ファイル（マニフェストなど）は、`app/` の下の `.json` として出力できます。
- 領域別のゲートは、PR 上の検査、または `--result-json` の結果を受け取る後段で実行する想定です。runner 自身は、リポジトリ内のほかのプログラムを実行しません。

## 行政機能を選択した要求の出力（`gov_output.py`）

行政機能（`gov/capabilities/catalog.json` の ID）を選択した要求に対して、生成物が持つものと、その検査を 1 つのモジュールに置いています。
選択の読み取り（Issue の `<!-- intake-capabilities-v1:... -->`）と、生成・修復・PR 検査からの呼び出しは #64 の側にあり、このモジュールは ID を受け取るだけです。Issue の文章は読みません。

| 関数 | 内容 |
|---|---|
| `rules(selected_ids, procedures=None)` | 生成・修復のモデルに渡す固定の規則。選択がなければ空文字列。Issue の文章は入らない（要求の名前は、これまでどおりデータ `issue.title` として渡る） |
| `findings(app_dir, selected_ids, procedures=None, base_manifest=UNKNOWN)` | 1 つの変更の指摘。`[]` が合格 |
| `tree_findings(app_dir)` | Issue なしで判定できる分。任意のコミットの `app/` に使える。`app/gov-manifest.json` がなければ `[]` |
| `provenance(selected_ids, files)` | あるコミットの `app/` のファイル（バイト列）が示す値と、その出所。ダッシュボード用（#63） |

生成物の契約（選択が 1 つ以上あるとき）:

- **設定** `app/gov-manifest.json`: チェックイン済みの `gov/contracts/gov-manifest.schema.json` に合う JSON（入れ子も含め、スキーマにないキーは不可）。
  `capabilities` に、選択された ID がすべて入っている。ID ごとに、カタログの `manifest_key` のブロックがある（形は `gov/capabilities/<ID>/manifest-contract.json`）。
  `capabilities` にない機能のブロックは書けない。契約の `example_` で始まる仮の値は残せない。
  選択されていない ID を足せるのは、変更の起点のコミットがすでにその ID を持っていたときだけ（生成済みのアプリの更新は続けられ、要求が選んでいない機能は有効にならない）。
- **画面** `app/index.html`（1 画面。画面は増やさない）:
  `capabilities` の ID ごとに `data-gov-capability="<ID>"` の要素、`programs` の値ごとに `data-gov-procedure="<値>"` の要素があり、設定にない値は付いていない。
  `data-gov-action` を付けた無効化されていない `button` / `input` / `select` / `textarea` が 1 つ以上、
  `data-gov-result` と `role="status"`（または `aria-live`）を付けた結果の要素が 1 つ以上あり、結果の要素は HTML の時点では空。スクリプトがあり、`app_name` が画面の文言にある。
- **手続き** `app/service.json`（行政手続き API の宣言。形は `gov_api/contract.py` の 1 か所）があるとき: `programs` はその `procedures` と同じ ID・同じ順で、
  `capabilities` に `citizen-agent-mcp` がある。版 2 の `workflows` の題名は画面に表示されている。宣言を必須にするかどうかは API の経路の規則（#52）で、ここでは求めない。
- `gov/` にチェックイン済みの見本の丸写し（JSON として同じ設定、256 バイト以上で同じ内容のファイル）は指摘になります。名前や手続きが見本と同じであることは指摘になりません。
- 選択がない要求には、規則も追加の画面もありません。

`procedures`（Issue が求める API の手続き）を渡すと、`programs` がちょうどその ID であることも確かめます。

これらはファイルを読むだけで、生成されたコードを実行しません。操作して結果が出ることは、ブラウザで確かめます。

```bash
python3 -m runner.gov_output_ui --app app              # 0: 合格（または行政機能の宣言なし） / 1: 不合格 / 2: 未実行（合格ではない）
python3 -m runner.gov_output_ui --app app --required   # 検査の関門として使う形: 未実行も 1（失敗）
python3 -m runner.gov_output_ui --doctor               # 見つかったブラウザと、それが起動するか
```

`app/gov-manifest.json` が機能を 1 つも挙げていない（またはファイルがない）`app/` には操作する画面がないので、何も実行せず 0 で終わります。
挙げているときは、ローカル固定テストと上の静的な検査に合格した `app/` だけを、一時的な写しとしてヘッドレスの Chromium で開きます。
`data-gov-action` の要素を 1 回ずつ操作し、空だった `data-gov-result` に文言が出て、スクリプトのエラーがないことを確かめます。

生成された JavaScript を実行します。ブラウザ自身のサンドボックスは有効のまま（`--no-sandbox` は使いません）、名前解決を止め、
すべての接続（ループバックを含む）を待ち受けのないプロキシへ向け、WebRTC の直接の通信を止めます。環境変数は `PATH` と一時的な `HOME` だけで、トークンは渡りません。
これはブラウザの設定による防御で、OS のサンドボックスではありません。秘密を持たない CI のジョブで実行してください。

ブラウザは Python の依存ではなく、実行する環境が用意します。自動ではダウンロードしません。

| 環境 | 使うブラウザ |
|---|---|
| GitHub Actions（`ubuntu-24.04`） | イメージに入っている Google Chrome（`google-chrome`）。追加の手順は不要 |
| 手元の macOS / Linux、常駐のファクトリー | `chrome-headless-shell`。画面のないセッション（launchd、SSH）でも動く。`npx --yes playwright@1.65.2 install chromium-headless-shell` で利用者のキャッシュに入り、自動で見つかる |

- 探す順は、`--browser` か環境変数 `GOV_OUTPUT_UI_BROWSER`（指定があればそれだけを使い、ほかで代用しない）、`PATH` の `google-chrome-stable` / `google-chrome` / `chromium` / `chromium-browser` / `chrome-headless-shell`、Playwright のキャッシュ。
  見つかったものを順に試し、起動できなかったブラウザは、そのブラウザ自身のエラー行を添えて報告します。
- Ubuntu 23.10 以降では、AppArmor の設定がある場所に入った Chrome だけがサンドボックスを作れます。別の場所に展開した Chromium は `No usable sandbox!` で止まるので、パッケージ版を先に試します。
- macOS のデスクトップ版 Chrome は、画面のないセッションでは起動に失敗します（`CVDisplayLink...`）。そこでは `chrome-headless-shell` を使います。
- `ci.gate` が候補を検査する子プロセスと、`python3 -m factory install` で登録した常駐サービスは、`HOME` が空か別の場所になります。そこでは `GOV_OUTPUT_UI_BROWSER` に実行ファイルのパスを指定します（この変数だけは引き継がれます。トークンは引き継がれません）。
- 単体テスト（`runner/tests/test_gov_output.py`）は、ブラウザが見つかれば 2 件の要求の画面を実際に操作します。見つかったのに起動できないときは失敗です。1 つも見つからない端末では skip になり、合格としては数えません。

## 実演（GitHub に接続しない）

保存済みのモデル出力を使い、手元の複製に対して最後まで通します。GitHub にも claude にも接続しません。

```bash
rm -rf /tmp/factory-demo && mkdir -p /tmp/factory-demo
git clone -q --bare . /tmp/factory-demo/remote.git

python3 -m runner run --offline --repo sota009/government_x --issue 101 \
  --issue-file runner/examples/demo_issue.md \
  --model-output runner/examples/demo_model_output.json \
  --remote-url /tmp/factory-demo/remote.git --state-dir /tmp/factory-demo/state \
  --yes --result-json /tmp/factory-demo/result.json

# できたブランチ（PR の head に当たる）を確かめる
git --git-dir /tmp/factory-demo/remote.git diff --stat main factory/issue-101

# 生成された app/ を取り出して、固定テストや PR 用の検査にかける
mkdir -p /tmp/factory-demo/tree
git --git-dir /tmp/factory-demo/remote.git archive factory/issue-101 | tar -x -C /tmp/factory-demo/tree
python3 -m runner check --app /tmp/factory-demo/tree/app --json
```

`--model-output` を外すと、同じ流れで実際に claude（ツールなし）を呼びます。
結果 JSON の `offline_pr` に、作成されるはずだった PR の題名と本文が入ります。
`--state-dir` だけを別の場所に変えて（別のマシンに当たります）もう一度実行すると、すでに claim があるため、何も生成せずに終了コード 3 になります（多重着手の防止）。

## テスト

```bash
python3 -m unittest discover -s runner/tests -p 'test_*.py'
```

ネットワークも GitHub の認証も使いません。git の側はローカルの bare リポジトリ、GitHub の API の側は記録するだけの代役で確かめています。claude は呼びません。

## ファイル

| ファイル | 役割 |
|---|---|
| `cli.py` | コマンドライン |
| `pipeline.py` | 全体の流れ、実行状態、claim の解除と再開 |
| `issue_spec.py` | Issue 本文の解析 |
| `generator.py` | ツールなしの `claude -p` の起動と、出力の受け取り |
| `safe_write.py` | 出力の検査と、安全な書き込み |
| `checks.py` | ローカル固定テスト |
| `gov_output.py` | 行政機能を選択した要求の出力の契約と検査 |
| `gov_output_ui.py` | 生成された画面をブラウザで 1 回操作する確認 |
| `gitops.py` | git（claim、commit、条件付き push） |
| `github.py` | `gh` 経由の GitHub 操作と、オフライン用の代役 |
| `render.py` | コミットメッセージ、PR 本文、コメントの文面 |
| `examples/` | 実演用の Issue 本文と、保存済みのモデル出力（どちらも架空の内容） |
