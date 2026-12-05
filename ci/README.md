# ci/ — 規約と検査

どの PC のどのエージェントでも同じ規約と検査を使うための場所です。
規約の正本は [`policy.json`](policy.json)、検査の入口は `python3 -m ci.checks`、道具の版は [`requirements-ci.txt`](requirements-ci.txt) です。
同じ検査を、手元（push の前）、ファクトリーの自動の流れ（push の前）、GitHub Actions（push の後、同じ SHA）で使います。
ワークフローは `.github/workflows/pr-checks.yml`。権限は `contents: read` のみで、シークレットは使いません。

## 規約（`policy.json`）

| 読み手 | 規約の届き方 |
|---|---|
| Codex、Cursor（対話） | リポジトリ直下の [`AGENTS.md`](../AGENTS.md)。規約のブロックは `policy.json` から生成する |
| Claude Code（対話） | 直下の `CLAUDE.md`。中身は `@AGENTS.md` の 1 行だけで、同じ文書を読み込む |
| 生成・修復のモデル（`claude -p`、ツールなし） | `runner/generator.py` が `policy.json` の `target:app`・`generator` 向けの規約をシステムプロンプトに入れる |
| レビューのモデル（`codex exec`、ツールなし） | `reviewer/review.py` が、差分の対象（`app/` の中か外か）に合う `reviewer` 向けの規約をプロンプトに入れる |

ツールを持たないモデルはリポジトリのファイルを読めないので、規約はコードから渡します。読むのはサービスを動かしているクローンの
`policy.json` で、Issue・PR・モデルの出力からは変えられません。

規約を変えるときは `policy.json` を直し、`python3 -m ci.policy --write` で `AGENTS.md` のブロックを作り直します。
`ci-static` は、`AGENTS.md` のブロックが `policy.json` と一致しない（`policy-drift`）、`AGENTS.md` がない（`agents-missing`）、
`CLAUDE.md` が `@AGENTS.md` だけでない（`claude-import`）、`policy.json` が読めない（`policy-invalid`）ときに失敗します。
`AGENTS.md` の規約は最低限の共通規約です。より細かい指示を別の場所に足すことは妨げませんが、公開物の `app/` には
指示ファイル（`AGENTS.md` `CLAUDE.md` `.cursorrules` など）を置けません（`ci-site` の `forbidden-file`）。

## 手元の準備（クローンごとに 1 回）

必要なもの: Python 3.12 以上、`git`、Node.js（`node` コマンド）。
Node.js は、`app/` の JavaScript の構文検査（`node --check`。実行はしません）と、Node.js でスクリプトを動かすテスト
（`factory_portal/tests` など）に使います。Node.js がないと、それらのテストは skip され、`ci.checks all` は成功しても
その部分を確かめていません。GitHub Actions には Node.js があるので、手元にも入れてください。
自動の流れは、このリポジトリの `app/` に JavaScript があるのに Node.js がないとき、公開しません。
対応する環境は macOS と Linux です。Windows は WSL2 の中で同じコマンドを使います（`runner` が POSIX のファイルロックを使うため）。

```bash
python3 -m ci.bootstrap              # <クローン>/.venv を作り、requirements-ci.txt の版（ruff・mypy）を入れる
.venv/bin/python -m ci.checks all    # push の前に毎回。終了コード 0 を確かめる
```

`ci.bootstrap` が触るのはクローンの中の `.venv/` だけです（`.gitignore` 済み）。ホームディレクトリや PC 全体の設定は変えません。
初回はパッケージの取得にネットワークが要ります。GitHub Actions も同じ `requirements-ci.txt` から入れます。

ruff・mypy が入っていない、または版が `requirements-ci.txt` と違う Python で `static` / `all` を実行すると、
`ruff-missing` `mypy-version` などの指摘で**失敗します**。飛ばして成功にはなりません。環境変数やオプションで緩める方法もありません。

## チェック名

| チェック名 | 内容 | ローカルでの実行 |
|---|---|---|
| `ci-static` | Python の構文、ruff（未定義名・未使用 import など）、mypy（テスト以外の型エラー）、資格情報らしき文字列、ワークフローの規則 | `python3 -m ci.checks static` |
| `ci-unit` | `<部品>/tests` を unittest で全部実行。`intake` `runner` `repair` `deploy` `ci` は、ディレクトリがあるのに `tests/` がない、またはテストが 0 件なら失敗 | `python3 -m ci.checks unit` |
| `ci-e2e` | `e2e/` の代表 1 件。要求文 → intake の Issue 本文 → runner の解析・生成物の書き込み・固定検査 → 公開可否の検査（モデルと GitHub は固定の架空データに差し替え） | `python3 -m ci.checks e2e` |
| `ci-site` | `app/` を公開してよいか：リンク切れ、`app/` の外への参照、外部スクリプト、資格情報、実在しそうな個人情報、開発機のパス、公開してはいけないファイル | `python3 -m ci.checks site` |
| `ci-gov` | 行政機能（[gov_gate/README.md](../gov_gate/README.md)）。`app/gov-manifest.json` の宣言を行政パックの契約と照合し、動作のゲートには、このクローンの `gov_api/` を `app/service.json` の宣言で実行して得た監査記録を渡す。観測できない機能は不合格。行政機能を使わないアプリは注記つきで成功 | `python3 -m ci.checks gov` |
| `ci-gov-ui` | `app/gov-manifest.json` が行政機能を挙げているとき、そのコミットの画面をランナーの Chrome で開き、1 回操作して結果が出ることを確かめる。挙げていなければ対象外で成功。ブラウザがない・起動しないときは失敗 | `python3 -m runner.gov_output_ui --app app --required`（ブラウザが要る。`ci.checks all` には含まれない） |
| `factory-ci` | 上の 6 つがすべて成功したときだけ成功。**マージや配備の判断にはこれを見る** | `python3 -m ci.checks all` と、上の `ci-gov-ui` のコマンド |

リポジトリの直下で、`.venv/bin/python`（上の準備で作ったもの）で実行します。終了コードは 0 が成功、1 が指摘あり。
`python3 -m ci.checks app` は、ファイルを読むだけの部分（資格情報・開発メモへの参照・規約ファイルの整合と、`ci-site`）だけを実行します。
ファクトリーがすべての候補にかける検査で、`all` の代わりにはなりません。
`ci-unit` の gov パイプライン試験は、リポジトリ内で `ci.checks static` を再実行します（PyYAML・ruff・mypy が要る。`python3 -m ci.checks unit` が未インストール時は `ci/requirements-unit.txt` と `ci/requirements-ci.txt` を自動で入れます）。

`ci-e2e` と `ci-site` は、対象（`intake/` と `runner/` の両方、または `app/`）がまだない間は `NOT RUN` と注記して成功します。
両方そろった後に E2E がスキップされた場合は失敗します。

## 公開の前に実行される検査

| 流れ | push の前に実行されるもの | 不合格のとき |
|---|---|---|
| 対話（Codex・Claude Code・Cursor・人） | エージェントまたは人が `.venv/bin/python -m ci.checks all` を実行する（`AGENTS.md` の規約）。仕組みでは強制しません | 原因を直して同じ検査をやり直す。直せなければ push しない |
| 自動の生成（`runner`、`factory` サービス） | `runner` の固定テスト → [`gate.py`](gate.py)：読むだけの検査（`ci.checks app` と同じ）→ 候補のツリーに対する `ci.checks all` | push しない。claim を解除して Issue に指摘を書き、サービスが上限まで生成からやり直す |
| 自動の修復（`repair`） | 同上（PR 全体の変更を対象にする） | push しない。修正 Issue に指摘を書き、試行 1 回として数えて次の修復に進む。上限で人に引き継ぐ |
| GitHub Actions | push された SHA に対して `pr-checks`（`factory-ci`） | `repair` が指摘を読んで修復する。マージは同じ SHA の `factory-ci` とレビューの両方が要る |

`gate.py` の決まり:

- 検査は、サービスを動かしているクローンのコードです。Issue・モデルの出力・候補のツリーは、どの検査を実行するかを選べません。
- 候補がこのリポジトリのとき、`ci.checks all` は変更の対象によらず必須です。ruff・mypy がその Python にない・版が違うときは
  不合格にして、準備のコマンドを示します。`factory` サービスは、その状態では起動しません（`--dry-run` を除く）。
  サービスは `.venv/bin/python -m factory install --repo <owner/name>` のように、準備した `.venv` の Python で登録・起動します。
- `ci.checks all` は、終了コードが 0 で、かつ 5 つの検査それぞれの結果が `pass`・指摘 0 件・`NOT RUN` の注記なしのときだけ合格です。
  結果が欠けている・読めない場合は不合格です。
- 判定に使う結果は、`ci.checks all --report <ファイル>` が最後に 1 回だけ書く報告ファイルから読みます。標準出力からは読みません
  （検査の単体テストは、失敗例の `CHECK_RESULT` を標準出力に出すため）。ファイルは `gate.py` とその子プロセスだけが知る一時ディレクトリに
  置き、テストには渡しません。報告がない・読めない・同じ検査が 2 件ある・必須でない検査が入っている場合は不合格です。
- テストが出した出力は、ログでは `    | ` を付けて引用し、その中の `CHECK_RESULT ` は `CHECK_RESULT[nested] ` に置き換えます。
  ログの `CHECK_RESULT ` で始まる行は、そのチェック自身の結果だけです。
- 「このリポジトリかどうか」は、目印のファイル（`ci/checks.py` `ci/policy.json` `.github/workflows/pr-checks.yml` `runner/pipeline.py`）の
  どれかがあるか、このクローンの最初のコミットを履歴に持つかで決めます。ファイルを 1 つ消しても検査は外れません。
- このリポジトリではないツリー（テストやオフラインの実演で使う小さなリポジトリ）では、読むだけの検査だけを実行します。
  `ci.checks all` は「未実行」として PR 本文とログに出し、合格には数えません。
- `app/` に JavaScript があるのに Node.js（`node`）がなくて構文検査（`js-syntax`）を実行できないとき、候補がこのリポジトリなら
  不合格です。小さなリポジトリでは「未実行」として出します。JavaScript のない候補に Node.js は要りません。
- `ci.checks all` は候補のツリーのテストを実行します。自動の流れが変えるのは `app/` の中のデータだけで、`app/` の外は `main` のコミットの
  ままです。子プロセスには資格情報を渡しません（環境変数は `PATH` など数個だけ、`HOME` は空の一時ディレクトリ）。
  ネットワークの遮断まではしていません。テストはネットワークを使わない約束です（規約の 4）。
- `ci.checks all` の中から別の `ci.checks all` は始めません（始めようとしたら不合格）。テストは小さなリポジトリを使うので、再帰しません。
- 手元のクローンと GitHub 上の `main` がずれていると、手元の検査と Actions の検査がずれます。サービスを動かすクローンは `main` に合わせてください。

## 失敗したときの結果の読み方（修復ループ向け）

```bash
# どのチェックが落ちたか（名前・結果・ログへのリンク）
gh pr checks <PR番号> --json name,state,bucket,link
# 落ちたジョブのログ
gh run view <run-id> --log-failed
```

各チェックはログに 1 行ずつ、機械で読める結果を出します。

```
CHECK_RESULT {"type":"check_result","check":"ci-site","status":"fail","errors":1,"warnings":0,
              "findings":[{"check":"ci-site","rule":"broken-link","path":"app/index.html","line":12,"level":"error","message":"..."}],"notes":[]}
```

`findings` の `path` と `line` が直す場所、`rule` が理由です。`level` が `warning` のものは失敗の原因ではありません。
同じ内容は GitHub の注釈とジョブの要約にも出ます。

## マージの手順

1. プルリクエストの最新のコミット SHA を控える：`gh pr view <PR番号> --json headRefOid -q .headRefOid`
2. その SHA の差分を、実装していない側がレビューする。
3. 同じ SHA で `factory-ci` が成功していることを確かめる：`gh pr checks <PR番号>`
4. レビューした SHA のままマージする（先に誰かが push していたら失敗するので、2 に戻る）：
   `gh pr merge <PR番号> --merge --match-head-commit <SHA>`
5. マージ後、`main` での `pr-checks` の結果を確かめる：`gh run list --branch main --workflow pr-checks --limit 1`

緑のチェックはレビューの代わりになりません。`.github/` や `ci/` を変えるプルリクエストでは、検査そのものが変わっているので、差分を特に確かめてください。
ブランチ保護は設定していないため、この手順を守ること自体は仕組みでは強制されません。

## ワークフローを足すときの規則（`ci-static` が検査）

- アクションはコミット SHA で固定する。
- `pull_request` で動くワークフローは、シークレットと書き込み権限を使わない。最上位に `permissions:` を書く。
- `pull_request_target` で動くワークフローは、プルリクエスト側のコードに触れない。
