# government_x

全体の設計は [docs/factory-design.md](docs/factory-design.md) にあります。

## PR の自動レビュー

ファクトリーが作った PR を GitHub から自分で見つけ、Codex CLI の独立した判定を PR のコメントに残します。
準備（`gh` と `codex` のログイン）、稼働中かどうかの確かめ方、実証の手順は [reviewer/README.md](reviewer/README.md) にあります。

```bash
python3 -m reviewer watch
```
