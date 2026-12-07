# 実装計画・受入条件

状態: DRAFT / 設計初版。以下は実装順序の提案であり、実装済みや正式なGitHub Milestoneを意味しない。

## 1. 開発単位

| ID | 開発単位 | 依存 | 成果 |
|---|---|---|---|
| I0 | 初期開発環境・品質基盤 | なし | Pythonパッケージ・検査・並列テスト |
| I1 | workspace・原本取得・共通モデル | I0 | 原本保存、取得記録、再取得制御 |
| I2 | まとめ/掲示板アダプター | I1 | 記事/レス抽出、したらば解析 |
| I3 | ChatGPT主導の探索・照合支援、MCP | I2 | 検索/取得/照合ツール、根拠付き原作対応 |
| I4-A | 作者識別・決定的分類snapshot | I3 | schema v4、exact trip、掲載根拠、分類参照 |
| I4-B | 外部Agent分類 | I4-A | 構造化task/result、検証、cache、文脈 |
| I5-A | 話構成・訂正・採否管理基盤 | I4-B | v6 snapshot、episode編集、根拠付きrevision |
| I6 | 連続実行・出力・実証 | I5-A | 再開、品質報告、章別JSON |
| I7 | 実証結果を基に拡張 | I6 | サイト追加、連携、必要なGUI等 |

I1〜I3では小さい実際のまとめ記事を使って探索→照合を早期に試す。全サイト対応、全文検索、GUI完成を待たない。初期の構成が複雑過ぎる場合は必要な境界を保持しつつ削減する。

## 2. I0: 初期開発環境

- WindowsネイティブPython 3.14、uvの互換性を確認。pyproject.toml、uv.lock、srcパッケージ、最小CLI、READMEの開発手順、.gitignore。
- Ruff lint/format、mypy strict、pytest、pytest-xdistを設定する。通常テストはネットワークなし。
- AGENTS.mdの製品コード65,536 bytes/1,500物理行、テスト50,000/100,000 bytesレビュー規約を検査する。stage-0 blobのバイト数・行数の計測、作業ツリー確認モード、承認例外の扱いをテストする。
- 並列・直列両方で同一の通常テストが成功する。独立DBと一時ファイルを使用する。serial/slow/e2eの意味と実行方法を文書化する。pytest-xdistでserial markerが自動直列化されないことを考慮する。
- 実作品データと環境固有ファイルがGitに入らないことを確認する。

受入: Ruff、mypy、サイズ検査（境界値を含む）、pytest並列/直列、diff-checkの最終結果。CIのrunnerは別途決定し、初期化をその決定待ちにしない。

## 3. I1: 取得・永続化

取得記録とraw artifactの物理モデル、HTTP取得、キャッシュ、HTMLファイル取込、リンク一覧、正規表現フィルタ、timeout/retry/delay、サイズ上限、明示再取得、SQLite migrationの最小実装。

受入: 原本バイト完全一致とhash、非成功応答の区別、同一入力の再実行で不要な重複なし、再取得変更を区別、Unicode/Windowsパス移動、失敗後再開、運用データから隔離されたテスト。

## 4. I2: アダプター

実際に取得できる最初のまとめサイトとしたらばを対象とし、共通モデル、目次・記事・原作リンク・投稿メタ抽出を実装。旧ログ解析の有用な処理を参考にする。

受入: 最小fixtureでレス数・番号・ヘッダ・本文の正確性、AA空白保持、文字コード、欠落・重複・壊れたHTMLの区別、目次ページ/記事/次ページの重複除去。第二のサイト構造を模したfixtureで共通インターフェースがサイト固有実装に依存しないことを確認。実サイト確認は別に記録。

## 5. I3: 原作探索・照合

ChatGPT等の外部Agentが探索を主導する。候補の絞込み、取得・解析、投稿照合、複数スレッド対応、証拠保存、MCP操作境界を実装する。独自の自律探索エンジンは先取りしない。詳細は [I3探索支援・MCP設計](i3-agent-discovery-design.md)。

受入: 模擬記事と複数候補の照合、同レス番号の別スレを誤同定しない、短い定型文だけで確定しない、欠落メタ・部分成功の保持、MCPから取得/解析/検索/照合/根拠保存が可能なこと。実証対象についてChatGPTが実際に探索し、可能なら1記事以上の元スレッドを根拠付きで確定する。実ChatGPT接続が未成立ならMCP単体実証と区別し、外部障害は到達範囲と理由を記録する。

## 6. I4: 作者・分類

I4-Aは実装済みの[exact trip作者識別・決定的snapshot契約](i4-author-classification-design.md)に従う。明示parse/runを受け、stable post ID、掲載逆参照、既存判断、証拠矛盾、unknown/heldを保持する。作者識別・掲載状態・暫定work membership・post kind・採否を分離する。実運用scopeでの隔離実証は[I4-A実証記録](i4a-yaruobook-isolated-proof.md)に示す。

I4-Bは[外部Agent意味分類契約](i4b-semantic-classification-design.md)に従い、schema v5、I4-A snapshotに紐づくimmutable task/result、ordinal順の前後context、fingerprint再利用、resultのscope/evidence/schema検証を実装する。外部Agentが明示的にtaskを取得・提出し、AAArchiveはProvider/LLMを呼ばない。I4-A・原本を変更しない。

I4-A受入は架空fixtureのidentity・重複掲載・観測競合・判断履歴・不正run検証、および隔離SQLite backupでの実作品集計。I4-B受入は架空fixtureで同作者別作品、対象chat/notice/setting/correction、reader、unknownを構造化resultとして保存し、不正scope/schema/evidence、atomic batch、task/result再利用、context/chunk、v4→v5保全を検証する。実作品workspaceのmigration・Agent分類result保存はレビュー/merge後に行う。

## 7. I5-A: 構成・訂正・採否管理基盤

schema v6のcurationはschema v7に移行し、TaskHub #321で分類とcurationの入力上限を共通1,000へ拡張し、scope付きしたらば正式cap aliasを追加した。明示I4-A run/semantic result/article orderから、1記事1暫定episode・掲載occurrence・未掲載作者候補・held/unknown診断を原文参照だけでseedする。revision付きatomic edit、episode統合/分割/順序、本文/補足section、採否/role、Unicode span、訂正/補足/重複/導入参照、post単位author override、effective projection、CLI/MCPのページング・診断を備える。

架空fixtureでは同じ記事内一括採否、episode merge/split、複合AA Unicode span、訂正projection、author override、atomic/replay、ページ/応答上限を検証する。I4-A/B・parse/rawは不変のまま扱う。実作品の意味判断・記事単位の順序根拠確定・全話の採否はAgent側で行う。I6 exportと本番migrationはこの実装単位に含めない。

## 8. I6: 統合実証

runで必要な工程を接続し、部分失敗・中断・再開、入力変更時の再利用、結果報告、JSON出力を実証する。旧章別JSON互換を必要な範囲で検証する。

初回実用受入:
- 利用者が作品名とまとめURLを指定した後の通常処理で、スレッド手動探索・レス個別選択・話範囲の人手指定を必須としない。
- 取得可能範囲について原作対応を記録し、作者投稿・作品所属・話区切りを構成する。
- 探索成功/未解決、照合数/対象数、分類別件数、話別投稿数、保留・修正件数を報告する。
- 生成JSONを再読込し、採用投稿・順序・原作参照・AA本文が一致することを確認する。
- 同一条件で再実行し、既存取得物と判定の再利用、重複防止を確認する。
- 不明・未取得範囲が残ればpartialとして記録する。サイト障害や原本消失は「全作品収録成功」としない。
- 下流利用の確認は小説化または静的サイト等で小さなサンプルを用いる。生成器そのものをAAArchiveに実装する必要はない。

## 9. 検証方針・未決事項

通常のテストは並列化できる架空fixture、fake HTTP、隔離DBで行う。実サイトsmoke、LLM検証、全作品受入は別実行し、SHA・条件・成果件数を記録する。既存の実作品原本は公開Gitに含めない。

初期値を実証後に決めるもの: 対応するまとめサイトの実際のHTML規則、探索予算・候補期間、照合ルールの閾値、分類バッチ量とProvider、SQLite物理schema、CLI詳細、完全性の数値目標、CI runner。GUI、追加掲示板、Workflow、小説等の生成器は実用上の必要性に応じて決める。未決を理由にI0〜I3の決定的処理を延期しない。
