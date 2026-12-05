# factory/ — 要求の受付からマージまでを、人の操作なしで進める常駐サービス

GitHub の Issue フォーム「App request」（[New issue → App request](https://github.com/sota009/government_x/issues/new?template=app-request.yml)、
正式な入口）に要求を 1 回送信すると、仕様化、Claude Code による実装の PR、GitHub Actions の検査、
Codex の独立レビュー、同じ PR の修復、マージ、Issue のクローズまでが自動で進みます。
ローカルの受付フォーム（`intake/`）から作った Issue も、従来どおり同じ流れに乗ります。
1 件ごとの承認、PR 番号の入力、ボタン、コマンドは要りません。実装・修復・レビューは既存の
`runner/` `repair/` `reviewer/` をそのまま使い、このパッケージは「次に何をするか」を決めて呼ぶだけです。

## 準備と登録（1 回だけ）

前提: Python 3.12 以上、`git`、`gh`（アカウント `o-shina` でログイン済み）、`claude`、`codex`（どちらもログイン済み）。

```bash
gh auth status           # o-shina が一覧にあること（ふだん使うアカウントが別でもよい）
codex login status
python3 -m ci.bootstrap  # このクローンの .venv/ に検査の道具（ruff・mypy の固定版）を入れる
python3 -m factory once --dry-run --repo sota009/government_x        # 読むだけ。いま何をするつもりかを表示する
.venv/bin/python -m factory install --repo sota009/government_x      # macOS の LaunchAgent として登録して起動する
```

サービスは push の前に GitHub Actions と同じ検査を手元で実行します（[ci/README.md](../ci/README.md)）。
検査の道具がない Python では `install` `watch` `once` は起動しません（`--dry-run` は除く）。`.venv/bin/python` で実行してください。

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
| フォームの開発要求（まだ仕様になっていない） | 受付（`intake/`）の検査と整形で、その Issue の題名と本文を仕様に置き換える（番号・作成者・ラベルはそのまま） |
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

仕様 Issue として扱うのは、次をすべて満たすものだけです（従来の経路。フォームのラベル `target:app` と `intake:request` の
両方を持つ、許可された作成者の Issue はこの経路では扱わず、次の節の条件だけで決めます）。

- 作成者が `o-shina`（`--login`）、OPEN、Pull Request ではない
- 本文に `## 達成したいこと` `## 仕様・制約` `## 完了条件` がある（`runner` が解析できる）
- 本文に、次のどちらかの目印がちょうど 1 つある
  - 受付（`intake/`）が作った Issue: 行全体が `<!-- intake-request-id: <24 桁の16進> -->`
  - 障害復旧（`resilience/`、#32）が作る修復依頼: 本文の 1 行目が
    `<!-- factory-incident v=1 key=<12 桁> class=app workflow=<名前> run=<実行 ID> sha=<40 桁> -->`（1 行目以外にあっても数えない）
- `repair` の修正 Issue（`factory-repair` の目印つき）ではない
- ラベル `target:factory`（ファクトリー本体の開発・運用）が付いていない。ラベルは対象から外す方向にだけ効き、
  `target:app`（生成アプリへの要求・修復）を付けても上の条件は満たせない。ラベルの無い以前の Issue は従来どおり扱う

### Issue フォームの開発要求（#37）

フォーム（`.github/ISSUE_TEMPLATE/app-request.yml`）の欄は必須の「What should be built」1 つで、
ラベル `target:app` と `intake:request` はテンプレートが付けます。開発要求として扱うのは、次をすべて満たすものだけです。

- GitHub が記録した Issue の作成者が `o-shina` または `sota009`（`factory/rules.py` の `REQUESTERS`）。
  本文・コメント・題名に書かれたアカウント名や目印は判定に使わない
- OPEN、Pull Request ではない、ラベル `target:app` と `intake:request` の両方があり、`target:factory` が無い
- 本文が、フォームの作る形そのもの（1 行目が `### What should be built`、空行、その下に要求文）。
  #85 より前のフォームの 1 行目 `### 何を作ってほしいか` も同じに扱う

GitHub の公開 REST API は、Issue がどのテンプレートから作られたかを返しません。そのため「フォームから来た」ことは
上のラベルと本文の形で判定しています。許可された 2 人のどちらかが同じラベル・同じ形の Issue を手で作った場合は
フォームからの投稿と区別できず、同じように処理されます（その 2 人は要求を出してよい人なので、扱いは変わりません）。
それ以外の人が作った Issue は、形とラベルが同じでも読むだけです。

処理は次の順で、どこで止まっても次の巡回が続きから 1 回だけ行います。

1. 本文の大きさ（8,000 文字まで）、制御文字、要求文の長さ（10〜4,000 文字）、資格情報らしき文字列を、受付と同じ検査で確かめる。
   最後の行が `Capabilities: id1,id2` のときは、その行を要求文から外し、ID を機能カタログ（`gov/capabilities/catalog.json`）と照合する
2. 受付の整形（`intake/formatter.py`。ツールなし・GitHub の資格情報なしの Claude Code）で仕様にする。
   `Capabilities:` の行が無くても、文章が個人AI向けの行政手続き API を求めていれば、整形係の型付きの判定と原文への規則が
   一致したときだけ `citizen-agent-mcp` を選ぶ（`intake/routing.py`）
   整形結果は Issue ごとの識別子で手元に保持し、再試行で整形し直さない
3. `o-shina` のアカウントで、受け付けた記録のコメントを 1 件残す
   （1 行目が `<!-- factory-form-accepted issue=<番号> request=<24 桁> spec=<仕様の指紋> -->`、続けて送信された原文の引用）
4. Issue の題名と本文を仕様に置き換える。番号・作成者・ラベルは変わらないので、PR の `Closes #<番号>` は要求そのものを指す

置き換えたあとの Issue は、次の条件で仕様 Issue として実装へ進みます: 上の作成者とラベルの条件、仕様の 3 つの見出し、
本文の `intake-request-id` がちょうど 1 つ、**その識別子と、いまの本文の指紋の両方が一致する記録コメントを `o-shina` が残している**こと。
本文の目印は書き換えられる文字列なので、それだけでは権限になりません。仕様にしたあとで本文が編集された Issue は、
記録と指紋が合わないので実装へ進みません（完了条件のチェックを付け外しするだけなら指紋は変わりません）。
これは作成者が `o-shina` でも `sota009` でも同じです。フォームのラベルを持つ Issue は、上の「従来の経路」では対象にしません
（フォームのラベルの無い、以前からの受付の Issue は従来どおりです）。
要求文の中に書かれた HTML コメントや目印は、要求文の一部として整形に渡るだけです。

受け付けられない要求（短すぎる・長すぎる・資格情報らしき文字列・カタログに無い機能の ID・制御文字・
個人AI向けの API を求めているのに確定できない／対象外の手続きである要求。後者は静的な画面として進めません。`intake/README.md`）と、
整形が 3 回続けて失敗した要求には、Issue に 1 回だけコメントして止めます
（`<!-- factory-flow-parked issue=N body=<本文の指紋> reason=form-<理由> -->`）。本文を直すと次の巡回でやり直します。
整形のあいだに本文が変わった・閉じられた・フォームのラベルが外された・`target:factory` が付いた場合は、
記録も書き換えもせず、次の巡回で見直します（書き換えで送るのは題名と本文だけで、ラベルには触れません）。
止めた印として数えるのは、`o-shina` のコメントの 1 行目にある目印だけです（引用された原文の中の同じ文字列は数えません）。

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
| 実装が失敗し続ける（既定 2 回） | Issue に 1 回だけコメントして止める（`<!-- factory-flow-parked issue=N body=<本文の指紋> reason=runner -->`）。本文を直すとやり直す。最後の失敗がローカル検査（段階 `test`）のときは目印に `gate=<検査の版>` を付け、サービスのクローンのローカル検査（`ci/` と `runner/checks.py` `runner/service_contract.py`。`ci.gate.revision`）がその版から変わったら、Issue に 1 回書いて（`<!-- factory-flow-gate-retry issue=N body=<本文の指紋> gate=<版> -->`）同じ上限でやり直す。同じ版では再開しない。`gate=` のない以前の目印は、直前の失敗が段階 `test` のものだけ 1 度やり直す |
| 修復が上限（既定 2 回）に達した | `repair` が修正 Issue と PR に 1 回だけ書いて止める（`<!-- factory-repair-handoff -->`）。新しい head が来るまで触らない |
| `main` の取り込みが競合する | PR に 1 回だけコメントして止める（`<!-- factory-flow-parked pr=N sha=<head> reason=base-conflict -->`） |
| 人が PR をマージせずに閉じた | 作り直さない（ブランチを消すと、次の巡回で実装からやり直す） |
| GitHub の一時的な失敗、ほかの担当が着手中 | その対象だけ間隔を空けて再試行（2 分から最大 30 分）。GitHub には書かない |

`resilience/` がこのクローンにあれば、実装のときに、そこで学んだ再発防止（`resilience.lessons`）を `runner` に渡します。

止まった対象があっても、ほかの Issue と PR はそのまま進みます。止めた印は GitHub に残すので、
`resilience/` はそれを手がかりに引き継げます（本文の修正、新しい修復依頼の Issue、ブランチへの push のどれでも再開します）。

## フォームの英語化（#85）を常駐サービスへ反映する

フォームの見出しは `main` に入った時点で英語（`### What should be built`）に変わります。常駐サービスは登録した
クローンのコードで動き、`main` を自分では取り込まないので、次の順で反映します。

1. #85 の PR を `main` にマージする。この時点から、新しい要求は英語の見出しで作られる。
2. 更新前のサービスは、英語の見出しの Issue を「フォームの要求」とも「仕様」とも見なさず、何も書かない
   （コメントも、止めた記録も残さない）。要求は OPEN のまま残る。日本語の見出しで出し済みの要求と、
   すでに仕様になった Issue・開いている PR は、更新前のコードがそのまま処理を続ける。
3. サービスが動いているクローン（または worktree）を更新して起動し直す。運用者が実行する。自動では行わない。

   ```bash
   cd <サービスが動いているクローン>
   git fetch origin && git merge --ff-only origin/main      # detached の worktree なら git checkout --detach origin/main
   python3 -m ci.bootstrap
   .venv/bin/python -m factory once --dry-run --repo sota009/government_x   # 待っていた要求が would-normalize と出ること
   # 起動し直す: LaunchAgent なら `.venv/bin/python -m factory install --repo sota009/government_x`（前の登録を置き換える）。
   # `watch` を直接起動しているなら、いまの巡回が終わってから止めて、同じ引数で起動し直す。
   ```

4. 更新後の最初の巡回が、2 のあいだに出された要求を拾って仕様にする（対象は GitHub のいまの状態から決まるので、取りこぼさない）。

更新後のコードは両方の見出し・両方の仕様の形を読むので、3 を先に済ませてから 1 をマージしても同じ結果になります
（その順なら 2 の待ち時間がありません）。戻すときは、テンプレートの見出しを戻すだけで足ります（更新後のコードは日本語の見出しも読みます）。
進捗ページ（`factory_portal/static/dashboard.js`）は別の変更で、英語の見出しを読むようになるまで英語の要求を一覧に出しません。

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
- フォームの Issue は（作成者が `o-shina` でも `sota009` でも）、仕様に置き換えたあとで本文を編集すると（完了条件のチェック以外）、記録と合わなくなり
  対象から外れます。PR が開いていても、その先の修復・マージは進みません。コメントは出しません。
  内容を変えたいときは、新しい開発要求を出します。
- 整形結果の手元の保持（`form-intake/`）を、記録のあと・置き換えの前に失うと、整形し直した仕様に対して記録コメントが
  もう 1 件付きます（仕様と PR は 1 件のままです）。
- フォームの要求の仕様化には、巡回 1 回ぶん（既定 60 秒）余分にかかります（仕様化の次の巡回で実装に着手します）。
- 実 GitHub で通した証跡はまだありません（下のテストは GitHub とモデルを差し替えたもの）。

## テスト

```bash
python3 -m unittest discover -s factory/tests -p 'test*.py' -t .
```

git はローカルの bare リポジトリ、GitHub は `tests/helpers.py` の `Hub`、モデルは固定の出力に差し替え、`runner` `repair` と
coordinator は本物を動かします。`test_form.py` は Issue フォームの経路です（`o-shina` と `sota009` それぞれの要求から
仕様化・実装の PR・マージまで、書き込みの前後での再起動と重複、対象外の作成者と形、閉じた Issue、dry-run、
受け付けられない要求、`Capabilities:` の行、配備前の検証が同じ Issue の完了条件を読めること）。
受付の形の Issue から マージとクローズまで、対象外の Issue・PR、古い SHA の合格、
`main` が進んだ場合、状態を失った再起動、同じ巡回の重複、2 台同時、上限に達した対象を確かめます。
`test_service.py` は、記録つきの代わりの `gh` コマンドで、アカウントの固定・読み取りだけの dry-run・常駐の登録内容を確かめます。

## 構成

| ファイル | 役割 |
|---|---|
| `flow.py` | 1 回の巡回（判断と、`runner` / `repair` / マージ / クローズの呼び出し）、手元の状態とロック |
| `rules.py` | 対象の判定（フォームの開発要求・仕様 Issue・ファクトリーの PR・`app/` だけか）と、投稿する文面 |
| `github.py` | `gh` での一覧・比較・マージ、使うアカウントの固定 |
| `service.py` | 一緒に動かすプロセスの起動し直し、LaunchAgent の登録 |
| `cli.py` | `watch` / `once` / `status` / `install` / `uninstall` |
