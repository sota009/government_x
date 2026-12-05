# ファクトリー設計書

作っているのは **ファクトリー**（開発の流れそのもの）です。開発要求を 1 件入れると、仕様の Issue、実装の Pull Request、検査、修復、配備までを、決まった担当と境界で進めます。

| 名前 | 何か | 場所 |
|---|---|---|
| ファクトリー | 今回の開発対象 | `intake/` `runner/` `ci/` `e2e/` `repair/` `reviewer/` `deploy/` `.github/workflows/` |
| 生成アプリ | ファクトリーが作る成果物。提出用アプリもここに作る | `app/`（静的な HTML / CSS / JS だけ） |
| 動作検証用の架空サンプル | ファクトリーが動くことを確かめるための入出力。提出用アプリではない | いまの `app/index.html`（「開発要求の受付デモ」）、各部品の `examples/` `fixtures/` |

`app/` の「受付デモ」はファクトリーが作った検証用のページで、ファクトリーの受付（`intake/`）とは別物です。

## 全体の流れ

```mermaid
flowchart TD
    subgraph LOCAL["オペレーターの PC"]
        S1["① 要求受付<br/>intake"]
        S3["③ Claude 実装 PR<br/>runner"]
        S5["⑤ 修復<br/>repair<br/>修正 Issue を 1 件作り、同じ PR を更新"]
        S6["⑥ Codex レビュー<br/>reviewer<br/>GitHub をポーリングして PR を自動発見"]
    end
    subgraph GH["GitHub"]
        S2["② 仕様 Issue"]
        PR["Pull Request<br/>factory/issue-N → main"]
        S4["④ GitHub Actions 自動テスト<br/>factory-ci"]
        GATE{"④ と ⑥ が<br/>同じ最新 SHA で合格"}
        MERGE["main"]
        S7["⑦ リリース対象をまとめる<br/>PR 番号を指定"]
    end
    subgraph CF["Cloudflare Pages（チーム限定）"]
        S8["⑧ 開発環境"]
        S9["⑨ 対象 PR ごとの動作検証"]
        S10["⑩ 同一成果物を本番へ"]
    end
    S1 -- "オペレーターが下書きを確かめて作成" --> S2
    S2 -- "オペレーターが番号を指定して起動" --> S3
    S3 --> PR
    PR -- "自動" --> S4
    PR -- "自動（ポーリング）" --> S6
    S4 --> GATE
    S6 --> GATE
    GATE -- "不合格：オペレーターが repair run を起動" --> S5
    S5 -- "同じブランチへ push、新しい SHA で再検査" --> PR
    GATE -- "両方合格：オペレーターがマージ" --> MERGE
    MERGE -- "自動：開発環境まで" --> S8
    MERGE -- "オペレーターが手動で起動" --> S7
    S7 --> S8 --> S9
    S9 -- "全部合格" --> S10
    S9 -- "1 件でも不合格" --> STOP["本番へは出さない"]
```

- ④と⑥は並行で、どちらも PR の head SHA を対象にします。両方がその SHA で合格したときだけマージします。
- ⑤は PR を作り直しません。修正 Issue を 1 件作り、同じ PR ブランチに push して、新しい SHA で④と⑥をやり直します。
- 本番に出るのは⑦を経由したときだけです。`main` へのマージだけでは、開発環境までしか進みません。

## 工程ごとの起動と入出力

| 番号 | 工程（部品） | 起動 | 入力 | 出力 | 失敗・再実行 |
|---|---|---|---|---|---|
| ① | 要求受付（`intake/`） | オペレーターが手元で起動 | 日本語の開発要求（公開してよい内容だけ） | 下書き。人が確かめる | 資格情報らしい文字列は整形前に断る。作成先が未設定ならドライラン |
| ② | 仕様 Issue（`intake/`） | 画面で「Issueを作成」 | ①の下書き | Issue。本文は `## 達成したいこと` `## 仕様・制約` `## 完了条件` | 要求から作る識別子を本文に埋め、同じ要求を二重に起票しない。確認しきれないときは作らない |
| ③ | Claude 実装 PR（`runner/`） | オペレーターが Issue 番号を指定 | ②の Issue と現在の `app/` | ブランチ `factory/issue-<番号>` と、`Closes #<番号>` の PR | ブランチを「無いときだけ作る」push で多重着手を防ぐ。失敗時は着手を戻す。同じコマンドで再開できる |
| ④ | 自動テスト（`ci/`、`pr-checks.yml`） | 自動（PR と `main` への push） | PR の head。読み取り権限だけ | `factory-ci`（静的検査・単体・代表 E2E・`app/` の公開可否がすべて成功で成功） | 理由を `CHECK_RESULT {...}` の 1 行で出す。push のたびに新しい SHA でやり直す |
| ⑥ | Codex レビュー（`reviewer/`） | プロセスはオペレーターが起動。PR の発見は自動 | PR の差分、Issue の完了条件、head SHA | SHA つきの判定を PR に残す | 同じ SHA は 1 回だけ。SHA が変われば再レビュー |
| ⑤ | 修復（`repair/`） | オペレーターが PR を指定 | 最新 head SHA に対する `factory-ci` の失敗と、レビュー担当の修正要求 | 修正 Issue 1 件と、同じ PR への修正コミット | 古い SHA への指摘は扱わない。head が差し替わっていたら止まる。ロックと本文の目印で二重起票を防ぐ。上限を超えたら人に引き継ぐ |
| ⑦ | リリース対象をまとめる（`release.yml`） | オペレーターが手動実行 | 本番に出す PR の番号 | ⑧〜⑩の 1 回の実行 | 対象 PR が条件を満たさなければ止まる |
| ⑧ | 開発環境へ配備（`deploy/`） | 自動（`main` へのマージ、または⑦） | マージ済み PR のマージコミットの `app/` | 開発環境の版 | 直接 push や `factory-ci` 未成功は配備しない。設定前は「waiting」で終わる |
| ⑨ | PR ごとの動作検証 | ⑦の中で自動 | `deploy/release-checks/<PR>.json`（どのパスに何が表示されるか） | PR ごとの合否 | 宣言が無い PR や不合格があれば本番へ出さない |
| ⑩ | 本番へ | ⑦の中で自動 | ⑨を通った成果物 | 本番の版 | 開発環境で確かめたのと同じコミット・同じ成果物だけ |

### ⑥のレビューが満たすこと

「独立した検査」とは、具体的には次の 4 点です。

1. 実装したモデル（Claude Code）とは別のモデル（Codex）が読む。
2. GitHub をポーリングして PR を自分で見つける。実装側のチャットや Claude からの通知には頼らない。
3. ④（決まった検査の合否）とは別に、差分と完了条件を読んで判定する。
4. どのコミットを見た判定かを、SHA つきで PR に残す。

修正要求は、⑤がすでに読める形式で出します（合格は `factory-review: approved` と `sha:`）。

```text
factory-review: changes-requested
sha: <対象コミットの 40 桁の SHA>

1. 直してほしいこと
```

## 境界

| 場所 | 動くもの | 権限 | 持たせないもの |
|---|---|---|---|
| オペレーターの PC | ①③⑤⑥ | オペレーターの `gh` の認証 | モデルにはツールも GitHub の資格情報も渡さない。生成物は実行しない |
| GitHub Actions（PR） | ④ | 読み取りだけ | シークレット、書き込み |
| GitHub Actions（`main`） | ⑦〜⑩ | Environment（`dev` / `production`）に置いた Cloudflare のトークン | PR からは起動しない |
| Cloudflare | ⑧⑨ 開発、⑩ 本番 | チームのメンバーだけが見られる | 開発環境を通らない本番配備 |

- Issue の文面とモデルの出力は、信頼できないデータとして扱います。指示としては読みません。
- 生成で変わるのは `app/` の下の静的ファイルだけです。ファクトリー自身のコードは変わりません。
- マージは、オペレーターが `gh pr merge <番号> --merge --match-head-commit <SHA>` で行います。ブランチ保護は設定していません。

## 起動手順

リポジトリの直下で実行します。前提は、`gh`（このリポジトリを操作するアカウント `o-shina`）、`claude`、`codex`（⑥で使う）にログイン済みであることです。

ふだんの `gh` のアカウントが別でも取り違えないよう、作業するシェルの中だけでアカウントを固定し、起動の前に確かめます。

```bash
export GH_TOKEN="$(gh auth token --user o-shina)"   # このシェルだけ。gh の既定のアカウントは変えない
gh api user --jq .login                              # o-shina と表示されることを確かめてから起動する
```


```bash
python3 -m intake                                    # ① ドライラン。http://127.0.0.1:8765/
INTAKE_GITHUB_REPO=sota009/government_x python3 -m intake                        # ①② Issue を作る
python3 -m runner run --repo sota009/government_x --issue <Issue番号>            # ③
python3 -m reviewer watch --repo sota009/government_x                            # ⑥（once / status もある）
python3 -m repair run --repo sota009/government_x --pr <PR番号> --reviewer <レビュー担当>   # ⑤
gh pr merge <PR番号> --merge --match-head-commit <SHA>                           # マージ
```

⑦は GitHub Actions の `release` を手動実行し、PR 番号を入力します。各コマンドの詳細は、部品ごとの `README.md` にあります。

## 実装状況

| 番号 | 状況 | 証跡 |
|---|---|---|
| ①② | 実 GitHub で確認済み | フォームのドライランと Issue の作成 → Issue #12 |
| ③ | 実 GitHub で確認済み | Issue #12 → PR #15 |
| ④ | 実 GitHub で確認済み | 検証用に入れたリンク切れを検知（[Actions 47481179133](https://github.com/sota009/government_x/actions/runs/47481179133)） |
| ⑤ | 実 GitHub で確認済み | 修正 Issue #18 → 同じ PR #15 を更新 → 再検査が成功（[Actions 47482173400](https://github.com/sota009/government_x/actions/runs/47482173400)）→ マージ、#12 と #18 を終了。実装は PR #19 で `main` |
| ⑥ | 実装中 | Issue #20。`reviewer/` に実装中で、実 PR でのデモはこれから |
| ⑦〜⑩ | コードは `main`、実環境での実証は検証中 | 実装は PR #23（開発・本番の 2 環境）で `main`。PR #15 を対象にした候補判定は実 GitHub で成功。実環境での実証は #24 で検証中 |

実環境の設定（Cloudflare Pages と Access、GitHub の Environment とシークレット）は Issue #9 で、担当は sota009 です。手順は `deploy/README.md` にあります。設定が済むまで、配備は Cloudflare に何も送らずに終わります。

## Slack 通知（未実装の案）

通知はまだ実装していません。入れるなら、ファクトリーを横断して人の対応や確認が要る 3 か所、つまり⑤が上限に達して人へ引き継いだとき、⑨の検証が失敗したとき、⑩の配備が完了したときに、GitHub 上の結果（Issue・PR・Actions の実行）とそのリンクをもとに送る想定です。⑥が PR を見つけるのは GitHub のポーリングなので、そこに Slack は要りません。チャンネルと送信の設定は未決定です。

まだ通していないもの: ⑥を含めた 1 周（Codex の修正要求 → ⑤ → 再レビュー → 合格）。⑦〜⑩の実配備は検証中です。
