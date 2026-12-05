# government_x の開発規約

Codex・Claude Code・Cursor と人が、どの PC でも同じ規約と検査で作業するための唯一の文書です。
下のブロックは `ci/policy.json` から生成しています。規約を変えるときは `ci/policy.json` を直して
`python3 -m ci.policy --write` を実行します（ずれは `ci-static` が検出します）。
自動の生成・修復・レビューに使うモデルには、同じ `ci/policy.json` の規約がコードから渡されます。

<!-- policy:begin (generated from ci/policy.json by `python3 -m ci.policy --write`; do not edit) -->

## 変更の対象

| Issue のラベル | 対象と、変更してよい場所 |
|---|---|
| `target:app` | 生成アプリ（公開物）。`app/` の中だけを変更する。 |
| `target:factory` | ファクトリー本体。`app/` の外だけを変更する。 |

## 規約

1. 1 つの変更は 1 つの対象だけを扱う。`target:app` は `app/` の中だけ、`target:factory` は `app/` の外だけを変更する。両方にまたがる変更は分ける。
2. 完了条件は、第三者が画面・コマンド・テストで合否を確かめられる形で書く。実装は条件ごとに、どこで満たしたかを示す。満たせない条件は隠さず報告する。
3. 画面の文言と要素は、要求された内容と、操作に必要な短いラベルだけにする。求められていない説明文・注意書き・装飾を足さない。
4. 振る舞いを変えたら、その振る舞いを確かめるテストを同じ変更で追加・更新する。テストはネットワーク・実際の GitHub・実際のモデルを使わない。（`target:factory` のみ）
5. 認証情報、実在の個人情報、開発機の絶対パスを書かない。
6. 検査が失敗したら、原因を直して同じ検査をやり直す。検査・規則・テストを弱めない、飛ばさない、未実行を合格として扱わない。直せないときは失敗の内容を添えて報告し、push もマージもしない。
7. 同じ種類の検査失敗が繰り返されたら、種類を分けたうえで、共有の API・型か、より安価な静的検査で不正な状態を作れなくする。実環境でしか判定できないことだけを実行時のテストに残す。報告には、追加した具体的な規則、元になった SHA または run、機械的なテストの証拠を添える（進め方は resilience/README.md）。（`target:factory` のみ）

## push の前に行う検査

対応する環境: macOS と Linux。Windows は WSL2 の中で同じコマンドを使う（runner が POSIX のファイルロックを使うため、WSL2 の外では単体テストが動かない）。

クローンごとに 1 回、リポジトリの直下で準備する（Python 3.12 以上。`.venv/` に `ci/requirements-ci.txt` の版を入れる）。

```
python3 -m ci.bootstrap
```

push の前に毎回、同じ直下で実行し、終了コード 0 を確かめる。GitHub Actions の `factory-ci` と同じ検査で、道具が入っていない・版が違う場合は失敗する。

```
.venv/bin/python -m ci.checks all
```

<!-- policy:end -->

検査の内容、失敗の読み方、自動の流れで実行される検査は [ci/README.md](ci/README.md) にあります。
