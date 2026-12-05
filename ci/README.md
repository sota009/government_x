# ci/ — プルリクエストの検査

プルリクエストと、マージ後の `main` で自動実行される検査です。
ワークフローは `.github/workflows/pr-checks.yml`。権限は `contents: read` のみで、シークレットは使いません。

## チェック名

| チェック名 | 内容 | ローカルでの実行 |
|---|---|---|
| `ci-static` | Python の構文、ruff（未定義名・未使用 import など）、mypy（テスト以外の型エラー）、資格情報らしき文字列、ワークフローの規則 | `python3 -m ci.checks static` |
| `ci-unit` | `<部品>/tests` を unittest で全部実行。`intake` `runner` `repair` `deploy` `ci` は、ディレクトリがあるのに `tests/` がない、またはテストが 0 件なら失敗 | `python3 -m ci.checks unit` |
| `ci-e2e` | `e2e/` の代表 1 件。要求文 → intake の Issue 本文 → runner の解析・生成物の書き込み・固定検査 → 公開可否の検査（モデルと GitHub は固定の架空データに差し替え） | `python3 -m ci.checks e2e` |
| `ci-site` | `app/` を公開してよいか：リンク切れ、`app/` の外への参照、外部スクリプト、資格情報、実在しそうな個人情報、開発機のパス、公開してはいけないファイル | `python3 -m ci.checks site` |
| `factory-ci` | 上の 4 つがすべて成功したときだけ成功。**マージや配備の判断にはこれを見る** | `python3 -m ci.checks all` |

リポジトリの直下で実行します。終了コードは 0 が成功、1 が指摘あり。
ruff と mypy は `pip install -r ci/requirements-ci.txt` で入ります。入っていない手元では、その 2 つだけ飛ばして注記を出します（CI では必須）。

`ci-e2e` と `ci-site` は、対象（`intake/` と `runner/` の両方、または `app/`）がまだない間は `NOT RUN` と注記して成功します。
両方そろった後に E2E がスキップされた場合は失敗します。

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
