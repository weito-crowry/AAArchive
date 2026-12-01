# 旧版機能の棚卸しと再構成

状態: 参考資料 / 旧版の静的調査に基づく

## 1. 調査対象と範囲

提供された8本のPythonスクリプト（001_download_links_html.py、002_ingest_shitaraba_to_sqlite.py、003_sqlite_thread_order_editor.py、004_episode_editor.py、005_episode_header_adder.py、005_sqlite_thread_viewer.py、006_build_static_site_tmpl.py、006_episode_post_selector.py）、README_004_export.md、unified-app-spec.md、todo.mdを根拠とする。旧版のコード・実作品データ自体は本リポジトリに転載しない。実行試験は未実施。仕様資料の記述とコードが異なる場合、確認可能な実装を優先する。

## 2. 既存機能と新区分

| 旧機能群 | 抽出した機能 | 新版での扱い |
|---|---|---|
| F01 プロジェクト | 作品単位の保存、プロジェクト名、入出力パス解決、再読込 | projectへ統合 |
| F02 Web収集 | URL取得、a[href]抽出、相対URL解決、URL/表示名include/exclude、正規表現、ドメイン制限、重複除去、一括取得、バイナリ原本保存、URL対応表、timeout/retry/delay/件数上限/UA、失敗継続 | acquisitionへ移植・改善 |
| F03 ログ解析 | encoding、タイトル、投稿境界、番号、名前、日時、uid、本文、HTMLタグ除去/エンティティ/改行空白、引用、フォールバック解析 | BoardAdapterへ。trip/email抽出を補完 |
| F04 保存・検索 | thread/post/anchor、原本参照、一括取り込み、更新、番号検索、名前/uid索引、FTS5 | repositoryへ再設計。FTS実利用は必要時 |
| F05 閲覧 | thread/post一覧、メタ表示、AA表示、フォント選択/登録/サイズ/タブ幅、ホバープレビュー、分割描画、タイトル/パス絞込 | CLI/JSON閲覧を先行。GUIは修正用途に後続 |
| F06 スレ順 | 自動採番、手動移動、DnD、CSV入力、保存 | 自動原作順序・手動overrideへ統合 |
| F07 話構成 | 話作成/削除/タイトル、開始終了レス、複数スレ範囲、展開、順序変更、DB保存、一括出力 | 記事照合を中心とする投稿集合管理へ |
| F08 投稿編集 | 任意/複数スレ投稿選択、範囲外追加、ヘッダ、削除/採否、作者名/uid一括操作、全話操作、上下移動、選択復元、DB補完 | 分類・curation・reviewへ統合。原本変更禁止 |
| F09 入出力 | 章別/全話JSON、本文あり/参照のみ、読込・選択復元、形式変換、編集結果保存 | 互換import/export。中間JSONの二重正本を解消 |
| F10 HTML出力 | 目次、話ページ、前後ナビ、サイドバー、Jinja2、CSS、AAフォント、引用リンク、エスケープ | 独立下流。初期必須外 |

## 3. 旧版の未完成・計画

投稿本文・投稿者・日時・注釈の個別編集（edits枠のみ）、汎用投稿順編集、全文検索UI、manifestからのサイト生成、include/header/editsのサイト反映、schema/参照/重複/欠番/順序検証、ヘッダ自動補完、非対話操作JSON、対象話指定、overlay、snapshot、diff、preview、安定ID、slug、timezone、削除投稿・画像・外部リンク管理。

新版で必要な参照整合性、採否、順序、安定ID、出典、再実行、構造化操作を優先する。旧版で計画されていた全てのGUIや中間manifestを再実装するわけではない。

## 4. 旧版から解消する問題

- source_pathに依存するthread identityをcanonical board/thread keyに変更する。
- 原作レス番号の自動再採番、復号時のerrors=ignore、trip/emailの未抽出を見直す。
- HTTPステータス未確認の保存、取得時刻・内容hash不足を解消する。
- INSERT OR REPLACEによる内部ID変化と参照消失を避ける。
- FTS5の既存レコード再構築を検索導入時に確認する。
- DB・JSONの編集結果分散、selection/itemsとincludeの優先順位差、絶対パス依存を解消する。
- スレッドの表示フィルタ中の再採番、話順入替のUNIQUE制約衝突を回帰観点に含める。
- ヘッダ追加時の同一投稿の重複、エピソード内順序の表現差を明示的な所属位置として扱う。
- サイト生成でinclude/header/editsが反映されない問題、レス番号単独の章内リンク衝突を下流の受入項目にする。
- 共通SQL、プロジェクトパス解決、AA表示用整形、フォント処理の重複をなくす。表示用整形は原作本文を変更しない。

## 5. 新規機能

旧版にはない中核要求はまとめサイト解析、原作候補探索、掲載レスとの照合、作者同一性、作品所属・種別分類、話構成の自動推定、訂正・補足・未掲載投稿の関連付け、判定根拠、再開と再利用である。

AA人物識別・台詞/表情/動作の解釈、人物辞書、世界設定、場面化、小説生成、原文との差分評価、NovelProduction、音声映像化は下流の将来候補。今回の主目的を達成する前提条件にしない。

## 6. 互換方針

旧版は維持し、データは読取り専用で参照する。既存の保存済みHTMLは取得を省略する入力にできる。章別JSONの実利用形式（meta/selection/items）との互換性を優先する。旧manifest形式（version/project_name/episodes）およびSQLite移行は必要性と実データを確認して対応する。旧データで既に失われたトリップや元番号等を推測で補わない。
