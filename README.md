# government_x

全体の設計は [docs/factory-design.md](docs/factory-design.md) にあります。

## 開発要求の出し方（正式な入口）

**[New issue → App request](https://github.com/sota009/government_x/issues/new?template=app-request.yml)** を開き、
「What should be built」を書いて送信します（フォームは英語です。#85）。書くのはこの 1 欄だけで、タイトル・ラベル・担当者を選ぶ必要はありません。
どの端末からでも送信でき、実行用の PC が止まっている間に出した要求も、復帰したときにまとめて処理されます。

処理するのは、GitHub が記録した Issue の作成者が `o-shina` または `sota009` の要求だけです（本文やコメントに書かれた
アカウント名は判定に使いません）。送信した Issue がそのまま仕様になり（英語の要求は Goal / Specification and constraints /
Acceptance criteria の英語の仕様、日本語を含む要求は従来どおり「達成したいこと」「仕様・制約」「完了条件」）、
同じ Issue に対して実装の PR が作られます。仕様の再入力・承認・手動のラベル付けはありません。

## 常駐サービス（要求の受付からマージまで）

開発要求が 1 件送信されると、仕様化、Claude Code の実装 PR、GitHub Actions、Codex の独立レビュー、
同じ PR の修復、マージ、Issue のクローズまでを、人の操作なしで進めます。対象は上のフォームの Issue、ローカルの受付
（[intake/](intake/README.md)）が作った Issue と、そこから作られた `factory/issue-<番号>` の PR だけです。
1 回だけの登録、稼働の確かめ方、対象の決め方、制限は [factory/README.md](factory/README.md) にあります。

```bash
python3 -m factory once --dry-run --repo sota009/government_x   # 読むだけ。いま何をするつもりかを表示する
python3 -m factory install --repo sota009/government_x          # macOS に常駐サービスとして登録する（1 回だけ）
python3 -m factory status --repo sota009/government_x           # 稼働中か、対象ごとの状況
```

[docs/factory-design.md](docs/factory-design.md) の「オペレーターが起動」「オペレーターがマージ」の各段は、このサービスを登録すると自動になります。

## PR の自動レビュー

ファクトリーが作った PR を GitHub から自分で見つけ、Codex CLI の独立した判定を PR のコメントに残します。
準備（`gh` と `codex` のログイン）、稼働中かどうかの確かめ方、実証の手順は [reviewer/README.md](reviewer/README.md) にあります。

```bash
python3 -m reviewer watch
```
