# factory/ — 要求の受付からマージまでを、人の操作なしで進める常駐サービス

受付フォームに開発要求を 1 回送信すると、Issue の作成、Claude Code による実装の PR、GitHub Actions の検査、
Codex の独立レビュー、同じ PR の修復、マージ、Issue のクローズまでが自動で進みます。
1 件ごとの承認、PR 番号の入力、ボタン、コマンドは要りません。実装・修復・レビューは既存の
`runner/` `repair/` `reviewer/` をそのまま使い、このパッケージは「次に何をするか」を決めて呼ぶだけです。

## 準備と登録（1 回だけ）

前提: Python 3.12 以上、`git`、`gh`（アカウント `o-shina` でログイン済み）、`claude`、`codex`（どちらもログイン済み）。

```bash
gh auth status           # o-shina が一覧にあること（ふだん使うアカウントが別でもよい）
codex login status
python3 -m factory once --dry-run --repo sota009/government_x   # 読むだけ。いま何をするつもりかを表示する
python3 -m factory install --repo sota009/government_x          # macOS の LaunchAgent として登録して起動する
```

`install` のあとは、ログイン時に自動で起動し、落ちても launchd が 30 秒後に起動し直します。
登録するのは、このクローンの場所・`install` を実行した Python・そのときの `PATH` です（`~/Library/LaunchAgents/` の plist）。
トークンは plist に書きません。権限や `gh` の設定は変えません。サービスが動かすのは、このクローンにあるコードです。

```bash
python3 -m factory status --repo sota009/government_x      # 稼働中か、最後の巡回、対象ごとの状況（読み取りのみ）
tail -f ~/.local/state/factory-flow/sota009__government_x/service.log
python3 -m factory uninstall --repo sota009/government_x   # 登録を解除して止める
```

macOS 以外や、launchd を使わない場合は `python3 -m factory watch --repo <owner/name>` を常駐の仕組みに登録します。

## サービスが動かすもの

`watch` は 1 つのプロセスで、次の 4 つを動かします。

| 動くもの | 役割 | 起動のしかた |
|---|---|---|
| coordinator（このパッケージ） | 下の「1 回の巡回」を 60 秒ごとに行う | サービス本体 |
| `python3 -m reviewer once` | Codex の独立レビュー。判定を PR のコメントに残す | 別プロセスで毎巡回。自分のロックと状態を持つ |
| `python3 -m resilience once --repo <owner/name> --login o-shina` | 障害の検出と復旧（#32）。`resilience/` がこのクローンにあるときだけ | 別プロセスで毎巡回 |
| `python3 -m intake` | 要求の受付フォーム（`http://127.0.0.1:8765/`） | 別プロセス。終了したら 30 秒後に起動し直す |

レビュー担当は別プロセスのままです。coordinator はレビューの中身に関わらず、GitHub に残った判定だけを読みます。
レビュー担当を別に動かしているときは `--no-reviewer`（同じマシンで二重に起動しても、後から来た方が譲ります）。
受付は `--no-intake`、障害復旧は `--no-resilience` で外せます。
`watch --dry-run` は、一緒に動かすプロセスにも書き込ませません（reviewer と resilience は `--dry-run`、受付はドライランで起動）。
`--codex-bin` はレビュー担当にそのまま渡します。

## 1 回の巡回

GitHub のいまの状態だけから、対象ごとに 1 歩進めます。

| 見つけたもの | すること |
|---|---|
| PR のない仕様 Issue | `runner` で着手 → 生成 → 固定テスト → PR（`Closes #<番号>`） |
| ファクトリーの PR。最新の head SHA の `factory-ci` かレビューが不合格 | `repair` で修正 Issue を 1 件作り、同じ PR ブランチに修正を push |
| 同じ head SHA で `factory-ci` が成功、レビューが `approved`、`main` の最新を含む | その SHA を指定してマージ → 仕様 Issue と修正 Issue を閉じる |
| 両方合格だが、`main` が先へ進んでいる | `main` を PR ブランチへ取り込む（新しい SHA）。検査とレビューをやり直してからマージ |
| どちらかがまだ出ていない | 待つ（次の巡回で見直す） |
| マージ済みなのに開いたままの仕様 Issue・修正 Issue | 閉じる |

マージの条件は、**同じ最新の head SHA** に対する 2 つの独立した判定です。古いコミットへの合格や、
古い `main` に対する合格では進みません。マージは GitHub に SHA を渡して行うので、判断のあとで head が
動いていたら GitHub が断ります（残る隙間は「制限」を参照）。

## 対象にするもの・しないもの

形で決めます。番号やタイトルの一覧は持ちません。

仕様 Issue として扱うのは、次をすべて満たすものだけです。

- 作成者が `o-shina`（`--login`）、OPEN、Pull Request ではない
- 本文に `## 達成したいこと` `## 仕様・制約` `## 完了条件` がある（`runner` が解析できる）
- 本文に、次のどちらかの目印がちょうど 1 つある
  - 受付（`intake/`）が作った Issue: 行全体が `<!-- intake-request-id: <24 桁の16進> -->`
  - 障害復旧（`resilience/`、#32）が作る修復依頼: 本文の 1 行目が
    `<!-- factory-incident v=1 key=<12 桁> class=app workflow=<名前> run=<実行 ID> sha=<40 桁> -->`（1 行目以外にあっても数えない）
- `repair` の修正 Issue（`factory-repair` の目印つき）ではない
- ラベル `target:factory`（ファクトリー本体の開発・運用）が付いていない。ラベルは対象から外す方向にだけ効き、
  `target:app`（生成アプリへの要求・修復）を付けても上の条件は満たせない。ラベルの無い以前の Issue は従来どおり扱う

ファクトリーの PR として扱うのは、次をすべて満たすものだけです。

- 作成者が `o-shina`、同じリポジトリ内のブランチ `factory/issue-<番号>` から `main` 向け、open、draft ではない
- 本文の末尾に `runner` の目印（`<!-- factory-runner {...} -->`）があり、その Issue 番号とブランチが一致する
- `<番号>` の Issue が上の仕様 Issue である
- 変更が `app/` の中だけ（変更ファイルの一覧を全件取得できたときに限る）

これ以外（運用の依頼、sota さん宛ての作業、フォークからの PR、ほかの人の PR、`gov/` や `.github/` を変える PR、
人が閉じた Issue や PR）は、読むだけで何も書きません。信頼する範囲を広げる設定はありません。

## 止まったものを回し続けない

| 状況 | 動き |
|---|---|
| 実装が失敗し続ける（既定 2 回） | Issue に 1 回だけコメントして止める（`<!-- factory-flow-parked issue=N body=<本文の指紋> reason=runner -->`）。本文を直すとやり直す |
| 修復が上限（既定 2 回）に達した | `repair` が修正 Issue と PR に 1 回だけ書いて止める（`<!-- factory-repair-handoff -->`）。新しい head が来るまで触らない |
| `main` の取り込みが競合する | PR に 1 回だけコメントして止める（`<!-- factory-flow-parked pr=N sha=<head> reason=base-conflict -->`） |
| 人が PR をマージせずに閉じた | 作り直さない（ブランチを消すと、次の巡回で実装からやり直す） |
| GitHub の一時的な失敗、ほかの担当が着手中 | その対象だけ間隔を空けて再試行（2 分から最大 30 分）。GitHub には書かない |

`resilience/` がこのクローンにあれば、実装のときに、そこで学んだ再発防止（`resilience.lessons`）を `runner` に渡します。

止まった対象があっても、ほかの Issue と PR はそのまま進みます。止めた印は GitHub に残すので、
`resilience/` はそれを手がかりに引き継げます（本文の修正、新しい修復依頼の Issue、ブランチへの push のどれでも再開します）。

## 再起動・二重起動

記録は GitHub にあります。手元の状態（`~/.local/state/factory-flow/<owner>__<name>/state.json`）が持つのは、
再試行の時刻と「変化があるまで触らない」の覚えだけで、消えても同じことを二度書きません。

- 同じマシンで 2 つ目を起動すると、ロックで断られて終了します。
- 別のマシンで同時に動いても、着手は `runner` の「無いときだけ作る」push、修復は `repair` のロック用ブランチ、
  マージは head SHA の一致が、それぞれ 1 つだけを通します。
- 途中で落ちた場合: 着手・push・PR 作成は `runner` の状態から再開、修復は `repair` のロックと修正 Issue から再開、
  マージ後にクローズ前で落ちたら次の巡回で閉じます。

## 制限

- 独立しているのは「誰が判定したか」です。実装（Claude Code）とレビュー（Codex）は別のモデル・別のプロセスですが、
  GitHub 上はどちらも `o-shina` のアカウントです。ブランチ保護は設定していません。
- `main` の最新を含むことはマージの直前に確かめますが、確かめてからマージまでの一瞬に `main` が進んだ場合は検出できません
  （GitHub のマージ API は head SHA しか条件にできません）。
- `factory-ci` が始まらない・取り消された、レビュー担当が 3 回失敗して諦めた、という場合は待ち続けます。検出と復旧は #32 の担当です。
- サービスは登録したクローンのコードで動きます。`main` の更新を自分では取り込みません。
- 実 GitHub で通した証跡はまだありません（下のテストは GitHub とモデルを差し替えたもの）。

## テスト

```bash
python3 -m unittest discover -s factory/tests -p 'test*.py' -t .
```

git はローカルの bare リポジトリ、GitHub は `tests/helpers.py` の `Hub`、モデルは固定の出力に差し替え、`runner` `repair` と
coordinator は本物を動かします。受付の形の Issue から マージとクローズまで、対象外の Issue・PR、古い SHA の合格、
`main` が進んだ場合、状態を失った再起動、同じ巡回の重複、2 台同時、上限に達した対象を確かめます。
`test_service.py` は、記録つきの代わりの `gh` コマンドで、アカウントの固定・読み取りだけの dry-run・常駐の登録内容を確かめます。

## 構成

| ファイル | 役割 |
|---|---|
| `flow.py` | 1 回の巡回（判断と、`runner` / `repair` / マージ / クローズの呼び出し）、手元の状態とロック |
| `rules.py` | 対象の判定（仕様 Issue・ファクトリーの PR・`app/` だけか）と、投稿する文面 |
| `github.py` | `gh` での一覧・比較・マージ、使うアカウントの固定 |
| `service.py` | 一緒に動かすプロセスの起動し直し、LaunchAgent の登録 |
| `cli.py` | `watch` / `once` / `status` / `install` / `uninstall` |
