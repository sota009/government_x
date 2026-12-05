# government_x

全体の設計は [docs/factory-design.md](docs/factory-design.md) にあります。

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
