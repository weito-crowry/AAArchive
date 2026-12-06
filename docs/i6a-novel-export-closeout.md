# I6-A 小説化用データ出力 closeout

## 実装範囲

- 基準: `main` `4d40ab05009dd938b2cf5d532ca27a6d366a31b7`、作業branch `feature/i6a-novel-export`。
- schema v6のI5確定revisionをread-only snapshotから出力するCLI、episode JSON/manifest、revision固定MCP `novel_episode_page`を実装した。DB schema、NovelProduction、既存のcuration判断は変更していない。
- 設計契約は[設計文書](superpowers/specs/2026-12-07-i6a-novel-export-design.md)。

## 実作品隔離出力

本番workspaceはSQLite Backup APIで`workspace/i3-agent-discovery-v3/project-8ea8c94a7b7646fb93150a74b7180348/i6-a-isolated/archive.sqlite3`へ複製した。コピーの`PRAGMA integrity_check`は`ok`。原本DBのSHA-256 `c377ba63750c60d106f2a329d168891df7a1dc561e0f7bdbf57c9c53fd1d33b5`と存在するSQLite sidecarのSHA-256はbackup前後で同一。以後のexport/MCP実証はコピーだけを使用した。

対象はproject `238c48bc-3445-47ab-ac44-416f88d3c9a1`、curation run 1、revision 160。active episodeは120話。`source_status=partial`（parse 150由来）、`article_coverage=complete`をmanifestに残し、partialをexport拒否条件にはしなかった。revision 160時点でpending、held、stale、order unknownはいずれも0。

| 指標 | run全体 | episodeに割当済みexport |
| --- | ---: | ---: |
| item総数 | 8,735 | 8,505 |
| included | 8,133 | 8,133 |
| excluded | 602 | 372 |
| unassigned excluded | 230 | 0 |
| pending / held / stale / unknown order | 0 / 0 / 0 / 0 | 0 / 0 / 0 / 0 |
| relation applied / rejected / pending | 166 / 2 / 0 | 166 / 2 / 0 |

applied relation 166件の内訳はcorrection 19、supplement 141、duplicate 6。rejected 2件はduplicate 1、supplement 1。unassigned 230件はmanifestの`unassigned_diagnostics`に本文なしで記録し、話本文には含めていない。

出力先はgitignoredな`workspace/exports/i6-a-yaruobook-run1-rev160`。manifest 1件とepisode順のJSON 120件（合計77,401,490 bytes）を出力した。

- [manifest.json](../workspace/exports/i6-a-yaruobook-run1-rev160/manifest.json) SHA-256: `77353d6f77a2dd86ed564b8617669a64203a55302cd5a5235ee271f0611104ec`
- [episode-0001.json](../workspace/exports/i6-a-yaruobook-run1-rev160/episode-0001.json): order 1のプロローグ
- `episode-0002.json`はorder 2の第1話。

CLI exportは終了コード0、wall time 7.065秒。manifestにある120 episode fileのSHA-256を再計算し、全ファイルを検証した。全8,133 included itemについて原文SHA、effective text SHA、segment連結一致を確認し、各segmentのsource範囲はDBの選択spanと一致した。21 itemに複数spanがあり、item 8710は3 segment。全19 applied correction targetの訂正後本文は既存projectionから得た本文と一致した。

## MCP実測

実作品backupを許可rootにしたin-process Streamable HTTP MCP appから、全120話を`novel_episode_page`で取得した。`item_limit=50`、`byte_budget=48,000`、revision 160を使い、返却cursorを順に追った。

- 1,088 MCP page calls、146.596秒。
- 合計48,444,319 response bytes、最大48,000 bytes/page（60 KiB上限以下）。
- 8,133 included item、11,375,518 Unicode文字を本文欠落・順序崩れなしで再構成し、episode export本文と照合した。

これは全話を順次読む実測である。通常の執筆では必要な1話だけを指定し、続きがある場合に返されたcursorで読み進める。既存のproduction MCP serviceは起動・再起動していない。

## 検証結果

- `uv run pytest -n auto`: 213 passed（40.65秒）。
- `uv run pytest -n 0`: 213 passed（68.21秒）。
- `uv run ruff check .`: pass。
- `uv run ruff format --check .`: pass（116 files）。
- `uv run mypy`: pass（92 source files）。
- `uv run python scripts/check_code_size.py --worktree`: pass（92 Python files）。`src/aaarchive/curation/novel_export.py`は36,618 bytes / 819行。既存`tests/test_curation.py`は86,771 bytesで責務レビュー対象として報告された。
- `git diff --check`: pass。

fixtureでは空白・改行・tab・全角空白、訂正、複数span、bonus role、body-free diagnostics、existing destination拒否、revision競合、100 KiB超マルチバイト本文のchunk再構成、MCP 60 KiB上限を検証した。

## 未実施

NovelProduction agentによる実執筆利用受入、production MCP serviceの再起動、main mergeは行っていない。今回の実作品データは隔離backupからの出力・読取検証だけに使い、Gitには含めない。
