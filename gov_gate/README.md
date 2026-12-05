# gov_gate/ — 行政パックを、通常の生成・修復・PR 検査につなぐ

Issue が行政機能（`gov/capabilities/catalog.json` の ID）を選択したときだけ、行政パック（`gov/`）の規則をモデルに渡し、
できあがった `app/` を同じパックのゲートで検査します。選択のない Issue には何も足さず、検査は注記つきで成功します。

| 段階 | 呼び出し元 | 渡す・検査するもの |
|---|---|---|
| 仕様化 | `intake/service.py` | `gov.adapter.inject("spec")` の文と、選択した機能の契約 |
| 生成 | `runner/pipeline.py` | `inject("build")` の文、契約、ランタイムが実際に答える purpose・範囲・ツール。push の前に `ci-gov` と同じ検査 |
| 修復 | `repair/loop.py` | `inject("repair")` の文と同じ事実。`ci-gov` の指摘は既存の修正 Issue に入り、同じ PR を直して、push の前に同じ検査 |
| レビュー | `reviewer/review.py` | `inject("review")` の文 |
| PR | `.github/workflows/pr-checks.yml` の `ci-gov` | PR の head のコミットを検査。`factory-ci` の必須の一部 |

選択は、受付が Issue 本文に書く固定のマーカーからだけ読みます（`runner/service_contract.py` と同じ読み手）。Issue の文章では選択できません。

## `ci-gov` が見るもの

```
python3 -m ci.checks gov [--root DIR]
```

1. **宣言（読むだけ）**: `app/gov-manifest.json`。`"capabilities": [{"id": ...}]` に、Issue が選択した機能がすべてあること。
   宣言された機能ごとに、パックの `manifest-contract.json` と同じ値のブロックがあること、パック自身の規則（`gate/capability_contracts.py`）を満たすこと。
2. **動作（観測する）**: 動作を判定するゲート（[`profile.json`](profile.json) が機能ごとに対応づける）には、アプリが書いたファイルを渡しません。
   このクローンの `gov_api/` を、その `app/service.json` の宣言で、空の SQLite に対して起動し、`gov_api/smoke.mjs` を実行して、
   ランタイム自身が書いた監査記録（`audit_events`）と同意（`consents`）、`tools/list` の答えを読みます（[`observe.py`](observe.py)）。
   それをパックのイベントの形に写して、`gov.adapter.check` でゲートを実行します。
   - `citizen-agent-mcp`: G4（監査記録の必須項目）、G8（宣言したツール・範囲・本人確認と、実際の呼び出しの一致）
   - `consent-ledger`: G7（実際に使われた purpose・項目が、宣言した同意の内側か）
   - `identity-link`: G1（記録に生の番号がないか）

観測しているのは、宣言で動く共通ランタイムの動作です。生成された画面の操作そのものは観測していません。

## 合格にしないもの

- アプリが出力した記録（ログ、イベント一覧、同意や受付の結果）は読みません。合格にも不合格にも影響しません。
- 記録するランタイムがこのファクトリーにない機能（`resident-prefill` `address-change-sync` `e-signature` `fee-payment` `notifications` `eligibility-rules`）と、
  `app/service.json` のない `consent-ledger` `identity-link` は「未観測」で不合格です。runner は、そういう選択の Issue を着手前に断ります。
- Node.js がない、ランタイムが起動しない、スモークテストが失敗する、PyYAML がない、のどれも不合格です。
- 候補のファイルは実行しません（`determine.py` を実行する G2 は使いません）。開く URL はループバックのランタイムだけです。

## 結果

`CHECK_RESULT` の行（修復ループが読む）に加えて、`GOVGATE_REPORT` にファイル名を渡すと、対象コミット、選択、ゲートごとの結果、
観測した記録の要約を JSON で書きます。GitHub Actions では成果物 `gov-gate-report` になります。
