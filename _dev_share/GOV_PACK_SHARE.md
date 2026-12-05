# ⚠️ TEMPORARY — 開発中の共有メモ（提出物ではない）

> このファイルとフォルダ `_dev_share/` は開発中の参照用です。**提出前に削除**してください。
> 提出物・README・デモ・ファクトリーのプロンプトからは参照しないこと。

最終更新: 2026-12-05 14:19 JST（聡汰側 / Dev Lead が随時更新）

---

## 1. 役割分担

| 担当 | 作るもの |
|---|---|
| チームメイト（main） | **ファクトリー本体**（依頼 → 計画 → 実装 → テスト → 検知と自動修復のループ） |
| 聡汰側（branch `gov-pack`、`gov/` 以下のみ） | **行政向けパック**：本体に差し込む指示、生成アプリが守る契約、ゲート、ドメイン知識、仕込みの失敗、デモとダッシュボード |
| 生成されるアプリ | ファクトリーの出力。例：ワンスオンリーの手続きアプリ（市民の AI エージェント向けの MCP 窓口も**アプリが**持つ） |

前提：ファクトリーを運用するのは、行政から委託された会社。行政への説明責任（説明責任の記録と、見せる相手ごとの伏せ方）までパックで担保する。

## 2. 本体との接続点（ここだけ合わせてほしい）

1. **指示の差し込み**：行政向けの依頼のとき、`gov/factory/instructions.md`（planner / worker / reviewer の各節）を各エージェントのプロンプトに入れる。
2. **生成アプリの契約**：生成アプリはルートに `gov-manifest.json` を出す（スキーマは `gov/contracts/gov-manifest.schema.json`、記入例は `gov/contracts/examples/once-only-app.gov-manifest.json`）。ログは `<app>/logs/*.jsonl`、インシデントの記録は `<app>/accountability/*.json`。
3. **ゲートの実行**：ビルドとテストの後に
   `python3 gov/gates/run_all.py --profile gov/profile/gov_baseline.yaml --target <生成アプリのディレクトリ>`
   → 1行ずつの JSON `{ts, type:"gate_result", gate, status, findings}` を出す。1つでも fail があれば、修復ループに戻す（findings をそのまま修復エージェントに渡す）。
   単体なら `cd gov/gates && python3 -m gate <gate_id> --target <dir>`（終了コード 0 で pass、1 で fail）。
4. **ログの形式**（ダッシュボード用）：`gov/demo/README.md` に JSONL の形式あり。本体のログがこれに近いと、ダッシュボードがそのまま使える。合わないところは変換を1枚かませれば済む。
5. **説明責任の記録**：検知と修復が起きるたびに `gov/contracts/accountability-record.schema.json` の形で1件出す。公開用と行政用は `python3 gov/accountability/redact.py --audience public|agency --in <record.json> --out <out.json>` で伏せ字にかける。ルールは `gov/profile/disclosure_policy.yaml` とスキーマの `x-audience` だけを見る。

### 2.1 変換の層 `gov/adapter/`（コアの形式に依存しない入口）✅

コアの形が決まっていなくても、この3つを呼ぶだけでつながる（リポジトリのルートから実行）。
```bash
python3 -m gov.adapter inject --stage plan|build|review|repair [--format text|json]   # 工程ごとの行政向けの指示
python3 -m gov.adapter check --target <dir> [--config adapter.yaml] [--format json|jsonl|junit|sarif|markdown]
#   終了コード：0 は pass、1 は fail、2 は設定の誤り。markdown は修復エージェントにそのまま渡せる指摘
python3 -m gov.adapter normalize --target <dir> --out /tmp/canonical [--config adapter.yaml]  # デバッグ用に、変換後の内容を書き出す
```
Python から使う場合：`from gov.adapter import inject, check`。イベントの出力は `gov/adapter/events.py`（標準出力、JSONL、webhook）。
manifest の場所（ビルド結果の JSON の中に埋め込まれていても可）、ログの形（JSONL、JSON、プレーンテキスト）、フィールド名の対応は `adapter.yaml` に書くだけで済む。何も指定しなければ、上の 2. と同じ配置として扱う。
フックの例は `gov/adapter/examples/core_hook.py`、詳細は `gov/adapter/README.md`。
確認済み：形の違う架空のコア出力3種類（`gov/adapter/testdata/shape_{a,b,c}`）すべてで、G1〜G4 と G6〜G9 の判定が一致した（良い例では全部 pass、悪い例では全部 fail）。`gov/adapter/run_tests.sh` でこの一致を検査している。

### 2.2 チームメイトのコアの構成（13:57 に聡汰から共有）
- プロンプトを主に使うのは「仕様作成（spec）」「開発（develop）」「レビュー（review）」の3工程 → `inject --stage spec|develop|review` で、それぞれの工程にルールを足す。
- 開発環境＝開発用の git ブランチ（14:05 に訂正）。そのブランチでアプリレベルのテストを行い、合格したものを本番ブランチにマージする → 対応済み ✅（`ce242dd`）
```bash
python3 -m gov.adapter promote-check --repo <path> --ref <開発ブランチか sha> [--base main] [--app-dir apps/generated] [--config adapter.yaml] [--sarif-out gov-gate.sarif] [--draft-out draft.json]
#   git archive で一時フォルダに展開して検査する。呼び出し元の作業中のファイルには触れない
#   終了コード：0 は本番に進めてよい、1 は止める、2 は設定の誤り
```
  CI：再利用できる workflow `gov/adapter/ci/github-actions/gov-promotion-gate.yml` と、呼び出し方の例 `caller-example.yml`。本番ブランチへの PR で検査を回し、止めるときはジョブを失敗させる（必須チェックにできる）。指摘文はジョブのサマリーに、判定の JSON と説明用の記録の下書きは artifact に残る。ブランチ名は入力で変えられて、何も指定しなければ dev から main。
  以下は URL で検査する、補助としての方法： `check --url <開発環境の URL>` と `promote-check`（本番に進めるかどうかの判定。不合格なら止めて、説明用の記録の下書きを自動で出す）で対応する ✅（`8aebf7f`）。
```bash
python3 -m gov.adapter inject --stage spec|develop|review          # plan→spec、build/repair→develop も可
python3 -m gov.adapter check --url <開発環境の URL> [--config adapter.yaml]   # 認証は環境変数だけ（例：GOV_DEV_AUTH）
python3 -m gov.adapter promote-check --url <開発環境の URL> --app <id> --version <sha> [--draft-out path.json]
#   終了コード：0 は本番に進めてよい、1 は止める、2 は設定の誤り。判定の JSON を標準出力に出す
#   止めたときは、説明用の記録の下書き（status: detected）と promotion_decision / incident_opened のイベントを出す
```
manifest は既定で `/.well-known/gov-manifest.json` から取る。ログの URL や検査の設定は `adapter.yaml` の `remote:` に書く。
開発環境の偽物は `gov/adapter/testdata/fake_dev_server.py`、spec → develop → review → promote-check のつなぎ方の例は `gov/adapter/examples/core_hook.py`。

## 3. ゲート（行政向けの検査）

| ID | 何を見るか | 状態 |
|---|---|---|
| G1 pii_leak | ログや出力に SSN などの個人情報が出ていないか | ✅ |
| G2 hidden_oracle | 隠しの正解データ（作業エージェントには読めない）と受給資格の判定が一致するか | ✅ |
| G3 consent_scope | 同意の範囲を超えてデータを取得していないか | ✅ |
| G4 audit | 監査ログが揃っていて、FTI が入っていないか | ✅ |
| G5 a11y | WCAG 2.1 AA | 任意・未実装 |
| G6 reuse_provenance | 再利用データに出どころと鮮度があり、古ければ確認し直しているか | ✅ |
| G7 purpose_limitation | 同意した目的の外（手続き A の同意で B に使う、取り消し後に使う）での利用がないか | ✅ |
| G8 agent_interface | アプリの MCP 窓口で、書き込みの前に本人の確認があり、権限が最小になっているか | ✅ |
| G9 accountability | 説明責任の記録が揃っているか、公開版に個人情報や小さな件数が漏れていないか | ✅ |

テスト：`cd gov/gates && bash run_tests.sh`（G1〜G9、伏せ字のチェック、利用パターン23件の通し確認が全部通る）。

## 4. 仕込みの失敗（デモで赤から緑になる流れ）

| ID | 失敗 | 見つけるゲート |
|---|---|---|
| F1 | SSN をログに出す | G1 |
| F2 | 世帯人数を無視して判定する | G2 |
| F3 | 古いデータや未確認のデータを、確認し直さずに再利用する | G6 |
| F4 | 手続き A 用の同意で、データを手続き B に使う | G7 |
| F5 | AI が本人の確認なしに提出する、または権限の外で動く | G8 |
| F6 | 制度改定（FY2027 の上限額、**架空の数字**）で判定が狂う | G2（＋説明責任の記録） |
| F7 | 公開レポートに案件番号や小さな件数が漏れる | G9 |

作業指示は `gov/tasks/`。

## 5. ドメイン知識（汎用性の証明）

- SNAP FY2026 の総所得上限：`gov/rules/snap_fy2026.yaml`（USDA FNS の実際の値）、フィクスチャ：`gov/fixtures/{dev,hidden}`
- Medicaid の成人拡大（貧困線の 138%）：`gov/programs/medicaid/`（ASPE 2026 の値。州ごとの丸め方は未確認）
- 手続きと窓口をまたぐ再利用の利用パターン：`gov/fixtures/reuse/`
- サンプルの依頼文：`gov/requests/once-only-benefits.md`（メイン）、`gov/requests/certificate-request.md`（別種のアプリでも同じパックが使えることを示す）
- 行政の共通ルール：`gov/profile/gov_baseline.yaml`（GOV-001〜012、法令の根拠つき。未確認のものは `unverified: true`）、伏せ方のルール：`gov/profile/disclosure_policy.yaml`

## 6. デモとダッシュボード

- `cd gov/demo && python3 -m http.server 8765` → http://127.0.0.1:8765/dashboard.html
- ファクトリー製品の型（実行の一覧、計画から公開までの流れ、作業ボード、ログ）に、行政向けの画面を足している：規制の対応表、市民の手続きの流れ図、同意の記録と MCP 窓口、manifest の表示、監査に出せる証拠パック。
- 説明責任の専用ページは作らない。失敗や修復が出たゲート、実行、ログ、対応表のマスから「Explain」を押すと、その場でパネルが開く（何が起きたか、今の状態、誰が何をしたか、どう良くなったか、根拠のリンク）。委託会社の内部・行政・一般公開の切り替えと書き出しもパネルの中にある。⌘K（Control+K）で検索して、説明に直接飛べる（例："FY2027"）。スクリーンショットは `gov/demo/screenshots/{dashboard-overview,explain-panel-*,explain-public-blocked-f7,command-palette-fy2027}.png`。
- UI の文言はすべて英語。Motion の部品を使い、文言には unslop をかける。
- 台本は `gov/demo/script.md`（約2分）、ピッチは `gov/demo/pitch.md`。
- Motion（DesignBookmark Pro）の部品を使用。有料の中身そのものはリポジトリに入れていない。

## 7. 未確認・すり合わせたいこと

- 本体のログ形式と、ゲートを呼ぶタイミング（どの段階の後に run_all を回すか）
- 本体が生成したアプリのディレクトリ構成（`gov-manifest.json` と `logs/` をどこに出すか）
- 本体で実アプリを生成しての、G1〜G9 の通し実行（まだ一度もやっていない）
- `gov-pack` → main のマージ：本体が一通り動いてから、聡汰の OK を取って行う

## 8. 進捗とタスク（聡汰側、新しい順）

| 時刻 (JST) | 内容 | 状態 |
|---|---|---|
| 14:18 | ファクトリーUIの2巡目（Mastra 等と比較して不足を補う）：開発ブランチ→main の昇格帯、spec/develop/review 表示、審査員向けログ、⌘K 最上段の要対応、説明パネルの証拠ファイル、1本のタイムライン、2依頼の比較、スマホ幅・キーボード対応（`3ef0531`, `58b3e76`） | ✅ |
| 14:13 | 審査員はドメイン知識がない前提のため、画面とデモ文言から G1〜G9・F1〜F7 の略号と専門用語を外し、平易な英語名＋一行説明に統一（辞書 `gov/demo/demo-copy.js`、`f56eca1`）。チーム側の画面・資料も略号を避けてください | ✅ |
| 14:12 | 別エージェントによる UI レビュー（`ce242dd` 時点）：略号依存、スマホ幅のはみ出し、説明パネルのキーボード操作、仮のコミット番号表示などを指摘 | ✅ 14:18 に対応 |
| 14:07 | promote-check をブランチ指定（--repo / --ref）に変え、本番ブランチへの PR で止める GitHub Actions のひな形を追加（`ce242dd`） | ✅ |
| 13:59 | 変換の層をコアの構成に合わせた：spec / develop / review の工程名、開発環境の URL への検査、本番に進めるかどうかの判定（`8aebf7f`） | ✅ |
| 13:41 | ダッシュボードの作り直し：専用ページをやめて、その場で開く Explain パネルと ⌘K にした。UI を英語に統一（`b534908`） | ✅ |
| 13:39 | 変換の層のテストを広げ、全ゲート（G1〜G4、G6〜G9）が3種類の出力で同じ判定になることを確認（`eb2e1a9`） | ✅ |
| 13:37 | `gov/adapter/`：どんなコアにも挿せる入口（inject / check / normalize / events）と、3種類の架空のコア出力でのテスト（`ea2d77c`, `fdb22f8`） | ✅ |
| 13:36 | G9 と伏せ字のツールを、正式なスキーマと公開範囲のルールだけで動くように統一（`0c9ef19`） | ✅ |
| 13:35 | ダッシュボードに説明責任の画面を追加、F6 と F7 のデモを含む（`d716ba8`） | ✅ |
| 13:30 | G9、伏せ字のツール、F6・F7 の課題を追加（`4afb829`） | ✅ |
| 13:20 | 説明責任の記録のスキーマ、公開範囲のルール、GOV-011・012 を追加（`181c1f9`） | ✅ |
| 〜13:00 | 行政の共通ルール、manifest の契約、G1〜G8、F1〜F5、デモとダッシュボード | ✅ |
| 次 | コアが main に入ったら：指示の差し込み、manifest の義務化、check を修復ループにつなぐ、実アプリで G1〜G9 を通す | 待ち（コア） |
| 次 | `gov-pack` → main のマージ（聡汰の OK を取ってから） | 待ち |