# government_x

開発要求を 1 件入れると、仕様の Issue、実装の PR、検査、修復、マージ、開発環境での検証、本番配備までを人の操作なしで進める **ファクトリー** を作っています。
設計の全体、進捗図、証跡は [docs/factory-design.md](docs/factory-design.md) にあります。

## 開発要求の入口

いまの入口（MVP）は、オペレーターの PC で動かすローカルの受付フォームです。起動と使い方は [intake/README.md](intake/README.md) にあります。今回の通し検証は、この入口から行います。

```bash
INTAKE_GITHUB_REPO=sota009/government_x python3 -m intake    # http://127.0.0.1:8765/
```

正式な入口は、このリポジトリの **New issue →「開発要求」** にします（Issue #37 の決定）。何を作ってほしいかを 1 項目だけ書いて送る形で、処理の対象は `o-shina` と `sota009` の投稿です。こちらは MVP の通し検証のあとに実装します。フォームも自動の取り込みも、まだ `main` にありません。

## 人が行うこと

- 開発要求を入れる（要求ごとに 1 回）。
- アカウントと Cloudflare の環境を用意する（最初に 1 回。Issue #9 で設置済み）。

仕様の再入力、Issue 番号の指定、PR の承認、修復コマンド、マージ、リリース対象の一覧、workflow の実行ボタン、タグ付け、障害時の人への引き継ぎは、通常運転では要らない設計です。

## いまの状況

| 範囲 | 状況 |
|---|---|
| ローカルの受付、Claude の実装 PR、GitHub Actions の検査、Codex の独立レビュー、同じ PR の修復 | `main` にあり、工程ごとに実際の GitHub で確認済み。工程の間は、まだ人がコマンドでつなぐ |
| 正式な入口（GitHub の Issue フォームと、投稿の自動取り込み） | 起票のみ（#37）。MVP の通し検証のあとに実装する |
| Issue の自動検出、修復の自動開始、自動マージ | PR #36（#30）が未マージ。オフラインのテストまで |
| 複数 PR のリリース候補の自動特定 | PR #34（#31）が未マージ。オフラインのテストまで |
| 開発環境への配備、全件検証、同じ SHA・同じ成果物の本番配備 | コードは `main` にあり、Cloudflare も設置済み。初回の配備と検証はまだ通していない |
| 障害の自動復旧と、確かめた学びを次の生成・検査へ戻す仕組み | PR #35（#32）が未マージ。オフラインのテストまで |

要求から本番までを無人で通した実績は、まだありません。

## 常駐サービス（要求の受付からマージまで）

受付フォームに開発要求を 1 回送信すると、Issue の作成、Claude Code の実装 PR、GitHub Actions、Codex の独立レビュー、
同じ PR の修復、マージ、Issue のクローズまでを、人の操作なしで進めます。対象は受付が作った Issue と、そこから作られた
`factory/issue-<番号>` の PR だけです。1 回だけの登録、稼働の確かめ方、対象の決め方、制限は [factory/README.md](factory/README.md) にあります。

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
