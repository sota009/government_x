# repair/ — PR の失敗・修正要求から、起票・修復・再検査まで

対象の PR を 1 つ明示して、手元で 1 回実行します。生成・検査・書き込み・git は `runner/` のものをそのまま使います。

```bash
python3 -m repair run --repo <owner/name> --pr <PR番号> --reviewer <レビュー担当のログイン> --yes
```

1 回の実行でやること:

1. PR の最新 head SHA について、`factory-ci` の結果と、信頼するレビュー担当（`--reviewer`）の修正要求を読む。
2. 失敗か修正要求があれば、修正 Issue を 1 件だけ起票する（元の Issue・PR・失敗した run／レビューの URL・対象 SHA を記載。生成アプリの修復なので `target:app` を付ける。リポジトリにこのラベルが必要）。
3. ローカルの担当がその Issue を受け取り（担当に設定）、ツールなしの Claude Code に `app/` の変更だけを作らせ、同じ PR ブランチへ push する。
4. 新しい SHA の `factory-ci` を待つ。まだ失敗なら上限（`--max-attempts`、既定 2 回）まで繰り返し、超えたら Issue と PR に書いて人に引き継ぐ。
5. 成功したら終了。その SHA のレビューとマージは、実装者とは別の担当が行う。マージ後に `python3 -m repair close` で修正 Issue を閉じる。

## コマンド

| コマンド | 内容 |
|---|---|
| `run` | 上の 1〜5。途中で止まっても同じコマンドで再開できる |
| `status` | いまの head SHA の CI・レビュー・修正 Issue を表示（読み取りのみ） |
| `close` | PR がマージ済みのときだけ、その PR の修正 Issue を閉じる |
| `unlock` | 異常終了で残ったロック用ブランチ `factory/repair-lock/pr-<番号>` を削除 |

`run` の終了コード: 0 = 成功またはすることなし、2 = 対象外（何も変更していない）、3 = 他の担当と衝突・head の差し替え、
6 = `factory-ci` の結果がまだない（再実行で再開）、7 = 上限に達して人に引き継いだ。

## レビュー担当の修正要求

`--reviewer` に指定したログインのものだけを読みます。次のどちらかで、現在の head SHA を指しているものが対象です。

- GitHub のレビューで「Request changes」（その SHA に対するもの）
- PR へのコメント（自分の PR には Request changes を出せないため）。1 行目と 2 行目は固定、3 行目以降が修正手順:

```text
factory-review: changes-requested
sha: <対象コミットの 40 桁の SHA>

1. 直してほしいこと
```

`factory-review: approved` と `sha:` を書いたコメントを後から出すと、その SHA の修正要求は取り下げになります。
生成するモデルは GitHub の資格情報もツールも持たないので、このコメントを自分で書くことはできません。
ただし、レビュー担当と実行者が同じアカウントの場合、独立しているのは「誰が判定したか」という運用だけです。

## しないこと・守ること

- 対象は、実行者本人（または `--trust-author`）が作った、同じリポジトリ内の、OPEN の、`factory/issue-<番号>` からの、`app/` だけを変える PR。
  別リポジトリからの PR、他人の PR、マージ後・クローズ後は扱わない。
- PR が変える `app/` の中身や Issue の文は実行しない。読むだけで、モデルにはデータとして渡す。モデルの出力は `runner` の検査を通ったものだけ書く。
- push の前に、`runner` と同じローカル検査（固定テストと [`ci/gate.py`](../ci/gate.py)）を通す。不合格なら push せず、試行 1 回として数える。
- push は「ブランチが見た SHA のままなら」という条件付き。修正 Issue が記録していない SHA に head が変わっていたら止まる。
  `factory/` が `main` の最新を PR ブランチへ取り込んだときは、その前後の SHA を修正 Issue に記録するので（`factory-repair-sync`）、差し替えとは扱わない。
- 二重起票の防止: このマシンのファイルロック、条件付き push で作るロック用ブランチ（1 台だけが勝つ）、修正 Issue 本文の目印の検索。
- 修復の回数は修正 Issue への自分のコメントから数えるので、再実行や別のマシンでも上限は同じ。

## テスト

```bash
python3 -m unittest discover -s repair/tests -p 'test_*.py' -t .
```

`runner/` が同じツリー（または `PYTHONPATH`）にないと、ループのテストは理由を表示してスキップします。
