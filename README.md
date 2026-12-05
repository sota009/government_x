# government_x

開発要求を 1 件入れると、仕様の Issue、実装の PR、検査、修復、マージ、開発環境での検証、本番配備までを人の操作なしで進める **ファクトリー** を作っています。
設計の全体、進捗図、証跡は [docs/factory-design.md](docs/factory-design.md) にあります。

## 開発要求の入口

入口は、オペレーターの PC で動くローカルの受付フォームです（`http://127.0.0.1:8765/`）。「アプリへの要求」を書いて 1 回送信すると、仕様の Issue ができ、完了画面に状態と Issue へのリンクが出ます。使い方は [intake/README.md](intake/README.md) にあります。

MVP のあと、入口をこのリポジトリの **New issue →「開発要求」** に移します（Issue #37）。何を作ってほしいかを 1 項目だけ書いて送る形で、処理の対象は `o-shina` と `sota009` の投稿です。

## 人が行うこと

- 開発要求を入れる（要求ごとに 1 回）。
- アカウントと Cloudflare の環境を用意し、常駐サービスを登録する（最初に 1 回）。

仕様の再入力、Issue 番号の指定、PR の承認、修復コマンド、マージ、リリース対象の一覧、workflow の実行ボタン、タグ付け、障害時の人への引き継ぎは、通常運転では要らない設計です。

## 常駐サービス（要求の受付からマージまで）

受付フォームに開発要求を 1 回送信すると、Issue の作成、Claude Code の実装 PR、GitHub Actions、Codex の独立レビュー、
同じ PR の修復、マージ、Issue のクローズまでを、人の操作なしで進めます。対象は受付が作った Issue と、そこから作られた
`factory/issue-<番号>` の PR だけです。1 回だけの登録、稼働の確かめ方、対象の決め方、制限は [factory/README.md](factory/README.md) にあります。

```bash
python3 -m factory once --dry-run --repo sota009/government_x   # 読むだけ。いま何をするつもりかを表示する
python3 -m factory install --repo sota009/government_x          # macOS に常駐サービスとして登録する（1 回だけ）
python3 -m factory status --repo sota009/government_x           # 稼働中か、対象ごとの状況
```

サービスは受付フォームと Codex のレビューも一緒に動かします。

## リリース（開発環境での検証から本番まで）

`main` の CI が成功すると、前回の本番版より後に `app/` を変えた PR をすべて集め、開発環境に配備して PR ごとに検証し、全件成功なら同じ SHA・同じ成果物を本番に配備します。PR 番号の入力、実行ボタン、タグ付けは要りません。判定と設定は [deploy/README.md](deploy/README.md) にあります。

開発環境での検証の失敗と本番配備の完了は、Slack に通知します。通知は知らせるだけで、合否には関わりません（[factory_notifications/README.md](factory_notifications/README.md)）。

## 状況（2026-12-05 時点）

1 件の要求が、人の操作なしで入口から本番まで通りました。

1. ローカルの受付の 1 回送信で Issue #42 を作成。
2. PR #45 が自動で作られ、GitHub Actions と Codex が同じ SHA で合格して自動マージ、#42 をクローズ。
3. `main` の CI が成功した回の [release 47489375223](https://github.com/sota009/government_x/actions/runs/47489375223) が PR #45 を集め、開発環境で検証して、同じ SHA・同じ成果物を本番に配備。

| まだ通していないもの | 状況 |
|---|---|
| 不合格になった PR の自動の修復 | `main` にある。PR #45 は 1 回目で合格したので、自動で始まる修復は実際の GitHub では通していない |
| 複数の PR が同時に対象になるリリース | 未確認 |
| 障害の自動復旧と、確かめた学びを次の生成・検査へ戻す仕組み | PR #35（#32）が未マージ。実際の障害からの復旧は未検証 |
| GitHub の Issue フォームの入口 | 起票のみ（#37）。MVP のあと |

証跡と経過は [docs/factory-design.md](docs/factory-design.md) の「実装状況」にまとめています。

## Issue の分類

受付から入るのは、生成アプリへの要求です。Issue はラベルで分けます。

| ラベル | 対象 |
|---|---|
| `target:app` | 生成するアプリの機能・変更・修復 |
| `target:factory` | ファクトリー本体の開発・運用・基盤 |

受付が作る Issue と、生成アプリを直す修正 Issue には `target:app` が自動で付きます。`target:factory` の Issue は、自動実装の対象から外れます。

## PR の自動レビュー

ファクトリーが作った PR を GitHub から自分で見つけ、Codex CLI の独立した判定を PR のコメントに残します。
準備（`gh` と `codex` のログイン）、稼働中かどうかの確かめ方、実証の手順は [reviewer/README.md](reviewer/README.md) にあります。

```bash
python3 -m reviewer watch
```
