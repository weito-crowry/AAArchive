# I6-A 小説化用データ出力設計

## 目的

I5-Aで確定したcuration revisionから、執筆agentが一話ずつ取得できる機械可読データを作る。I5のprojection/effective textを正本とし、原作収集、意味判断、採否、本文の修正は行わない。

## 範囲

- schema v6をread-onlyで読み、全episodeまたは指定episodeのJSONとmanifestを新規出力先へ作る。
- included itemだけをmain/supplement本文へ出す。roleは保持し、bonus等をmainへ読み替えない。
- excluded、pending、held、stale、order unknown、関係状態を件数と診断に残す。
- NovelProduction側のデータやAPIは変更しない。MCPから任意のfilesystem pathを受け取らない。

## 採用する構成

既存の`CurationProjection`と同じ選択span・適用訂正処理を再利用する。従来どおりeffective textはspanの区切りなし連結とし、追加で各spanの訂正後本文・原文位置・effective出力範囲を保持する。連結値は各segmentの連結と一致させ、SHA-256はDB本文およびUTF-8 effective textの各文字列から計算する。

新しい`NovelExportService`がSQLiteをread-only接続し、明示的read transaction内でrun revision、episode、item、body、relationを読む。CLI出力全体をこのsnapshotから組み立てる。開始時に要求revisionと異なる場合は中止し、読み取り中は同一snapshotを維持する。ファイルは一時directoryへ書き、全JSONとhash付きmanifestの完成後にdirectory単位で公開する。既存destinationは変更しない。

## JSON契約 v1

各`episode-NNNN.json`はschema/format version、project/run/revision、episode ID/順序/状態/title/source article、source statusとarticle coverage、episode内状態別件数、`main_items`、`supplement_items`、`diagnostics`を含む。included itemはitem ID、section、role、item_order、採用理由、classification/semantic参照、article parse/listed ordinal、原作thread parse/ordinal/observation ID、取得可能なら原作投稿番号と日時、source body SHA、effective SHA、effective text、順序付きsegment情報、関連relationとevidence observation IDを含む。

segmentはUnicode code pointのsource半開区間、effective textの連結内半開区間、訂正後segment textとSHAを持つ。全体effective textは従来projectionと同一になる。source text自体を整形・trimせず、JSON decode後に先頭末尾空白、改行、tab、全角空白を保持する。relationのreason/evidence JSON/referenceは本文とは別のprovenance objectとして保持する。

診断itemは本文を含めず、acceptance/eligibility/stale/reason/source locatorを含む。未知順、partial/unknown coverage、未解決状態があってもexport自体は許可し、manifestと診断に明記する。stale itemは執筆本文へ含めず診断へ出す。partial sourceは失敗扱いにしない。個別included itemの`effective_segments`が`InputValidationError`を返した場合は、そのitemをstaleとして本文から除き、`body_unavailable`診断に記録して残りのitem/episodeのexportを続ける。revision検証、DB読取、その他の予期しない失敗ではstaging directoryを破棄し、出力directoryを公開しない。

manifestはformat/schema version、project/run/revision、全episode数と出力対象、順序、export対象episode集計とrun全体集計、unassigned itemの本文なし診断、source completeness、episodeファイルごとの相対file name・SHA-256・item countを持つ。未割当行は執筆本文に混ぜない。file nameは順序に基づく固定数字形式とし、titleや作品情報をパスへ使わない。

## CLI契約

`aaarchive curation export --workspace ... --curation-run-id ... --expected-revision ... --output ... [--episode-id ...]`。`--expected-revision`は必須。出力先は存在しないdirectoryで、既存成果物を上書きしない。全件と単一episodeは同じJSON contractを使う。

## MCP契約

`novel_episode_page`はproject/run/episode/expected revisionとitem offset、body offset、item limit、byte budgetを受け取る。offsetはepisode内included item順と、itemのeffective concatenation上のUnicode code point位置。応答に同じrevision、episode counts、item metadata、body chunk、effective SHA、span境界、次の明示offsetを返す。60 KiB以下に収め、本文がbudgetを超えるときは一itemを複数chunkにする。後続pageの要求revisionが現在revisionと異なればエラーにし、異なるrevisionのpageを黙って混在させない。

## 曖昧状態と境界

source partialは利用可能な範囲を出し、partial表示する。article coverage partial/unknown、provisional/unknown order、pending/held/staleも過剰な拒否条件にせず、状態・件数・診断へ残す。未included本文はmain/supplementへ出さない。episode別分割を維持し、後話を前話の本文へ含めない。適用訂正の本文だけ既存projectionどおり反映し、supplement/reference/author noteは独立relation/provenanceのまま保持する。

## 検証

架空fixtureでspan境界、先頭末尾空白、改行、tab、全角空白、適用訂正、bonus role、non-included diagnostics、revision競合、既存destination拒否、60 KiB paging、長文再構成を確認する。実作品はSQLite Backup APIで作った隔離DBから120話を出し、revision 160、8133 included、602 excluded、166 applied、2 rejected、0 pending、0 stale、article coverage complete、source partialを照合する。manifestの全file hashを再計算し、出力はgitignore対象へ置く。
