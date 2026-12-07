# I4-A 作者識別・分類snapshot設計

状態: 実装契約。2026-12-04に依頼されたI4-A範囲を定める。既存のI3・データモデル・アーキテクチャを引き継ぎ、I4-B/I5の範囲を含めない。

この文書のschema v4はI4-A導入時のmigration契約を示す。I4-Bのschema v5は既存I4-Aテーブルを保全したままsemantic task/result表を追加し、現行schemaをv5とする。

## 意図と成果

既存のI2原作投稿観測とI3のMatchRun/MatchCandidate/MatchDecisionを再利用し、明示された記事parse・照合run・原作thread parse・作者identityから、決定的で再利用可能な投稿分類snapshotを作る。入力と規則のfingerprintが同じ場合は既存runを返し、異なる入力は新しいsnapshotとして残す。

I3の採用・棄却・保留判断やI1/I2の原本・観測を更新しない。全件のmatch_decideを要求しない。分類結果は原作観測・掲載記事・照合候補をたどれるが、原本文は含めず、既存parsed_getのparse/ordinal参照で必要な本文を読む。

## 目標・対象外

目標:

- exact trip aliasによる対象作者識別を複数alias対応で行い、UIDだけでは作者を確定しない。
- 記事掲載状態、作者判定、作品所属、投稿種別、採否を独立した列として保存する。
- stable post IDを軸に複数parse観測をまとめ、同じpostの重複掲載を別の掲載行として保持する。
- 既存I3 decisionとの矛盾、match evidenceの矛盾、観測間のtrip/body等の矛盾を隠さずholdとして残す。
- schema v3からv4へ明示migrationし、旧記録を保つ。
- MCPからidentity作成、分類run作成、run一覧/状態、投稿分類のfilter/page参照を提供する。

対象外:

- 外部LLM/API、意味的な作品所属・種別判定、Agentタスク/cache/context。
- episode構成、訂正・補足関係、採否の判断・編集、export。
- I3のMatchCandidateやMatchDecisionの更新。
- 原本再取得・再解析、既存作品workspaceの本番DB変更。
- tripの正規化、UID単独の作者推定、trip変遷の自動推定。

## 検討した方法と採用

1. **SQLite schema v4に不変snapshotと参照表を追加する。採用。** 既存のSQLite正本、明示migration、parse観測参照、I3 decision履歴と同じ境界を使える。filter/page参照と重複掲載の逆参照が可能で、再実行をfingerprintで再利用できる。
2. SQLite外のJSON sidecarへ全分類を書く。MCP応答に載せやすい一方、workspaceの正本から分離し、I3判断との同一transaction/fingerprint、投稿別filter、再利用、逆参照を別管理する必要があるため採用しない。
3. MCP tool handler内で直接SQLと分類を実装する。実装箇所は短くなるがCLI・テスト・MCPが別ロジックになり、既存のcore service境界に合わないため採用しない。

## 入力契約

分類runは次の入力を受ける。

- workspaceのproject ID。
- author identity ID。identityはproject単位で不変作成し、label、指定者（user/agent）、根拠、exact trip alias集合を保持する。alias値の大小・記号・空白を正規化せず、完全一致で比較する。alias集合は重複不可。将来の適用期間・board/thread範囲を追加できるようaliasを独立行にするが、I4-Aでは期間・範囲の指定や推論をしない。
- 原作thread parse ID集合。1–50件。すべて当該projectのthread parseであり、succeeded/partialを許す。
- article parse ID集合。1–200件。すべて当該projectのaggregator_article parseであり、succeeded/partialを許す。
- selected MatchRun ID集合。article parseと一対一で、各run.article_parse_idが指定parseと一致し、全runが当該projectに属すること。runのcandidate_parse_idsは指定原作parse集合の部分集合でなければならない。runとparseのinput fingerprint/rules revision/statusをsnapshot入力に含める。
- article coverage: complete、partial、unknown。省略時はunknown。completeは呼出元が渡したarticle parse集合が分類対象scopeを網羅すると明示する値である。対象外記事の網羅性をプログラムが推定しない。

指定された実運用値は25原作parse、120記事parse、対応する120 selected match runであり、ID配列は入力上限内に収まる。上限200/50/200を設定し、120件のMCP要求でも本文や全match evidenceを要求・応答しない。

## 照合行の検証と掲載参照

各selected MatchRunの各listed_posts行について:

1. 各candidateのpost_observation_id、evidence.observation_ids、evidence内observation_evidenceが指定原作parse集合内にあり、match runのcandidate parse poolにも含まれることを検証する。代表観測と証拠参照が同一安定post IDを指すことを確認する。不一致はその掲載行をheldにする。安定post IDがないcandidateは、同じthread/numberの観測対応があってもlinkedにせず、`stable_post_id_missing`理由でheldにする。held後も特定できるcandidate ID、post observation ID等の参照は保持する。
2. 矛盾のないmatched candidateが一つだけなら決定的な暫定対応として利用できる。active holdが掲載行のいずれかのcandidateにあれば、adoptとの併存を含め掲載行全体をheldにする。active adoptは、reject後に残るmatched candidateがちょうど一つで、adopt対象がそのcandidateであり、証拠に矛盾がない場合に選択根拠になる。reject後も複数matchedが残る場合はadoptがあってもheldにする。明示rejectは該当candidateを除外し、それで残ったmatched candidateが一つなら利用できる。複数matched、判断の矛盾、matched証拠の矛盾はheldにする。I3 matcherが保存した別candidateのambiguous/conflict証拠は代替候補として保持し、矛盾のない唯一matchedを妨げない。
3. 選択candidate自身のconflictsとその観測別conflictsが空であることを確認する。candidate、決定行、掲載行、原作観測のすべての参照をclassification側からたどれるように保存する。I3 decision行は読取専用で、理由・actor・revisionを変更しない。
4. linked対応にはarticle_parse_id、listed_post_id、ordinal、match_run_id、match_candidate_id、stable post IDまたは原作post_observation IDを保存する。同じ原作postが複数記事に載る場合はpost分類行を一つにまとめ、各掲載行を別々に保持する。held行は候補IDと、特定できる範囲のstable post/observation IDを失わない。
5. 不正project/parse/run、one-to-oneでないrun対応、原作parse集合外への参照などrun全体の入力契約違反は永続化前に拒否する。掲載行固有の未一致・複数matched・矛盾は全runを捨てずheld行として保存する。

## 分類の決定規則

actor:

- target_author: 競合のない観測tripがidentityのexact aliasと一致する。
- other_author: 競合のない非空tripが存在し、identity aliasのいずれにも一致しない。これは選択scope上の非対象tripを表し、現実の作者個人を特定する値ではない。
- unknown: tripがない、trip観測が矛盾する、または観測の矛盾によりidentity判定を安全に選べない。UID単独ではtarget_authorにしない。

同一stable post IDの複数観測はtrip/name/uid/datetimeの既知値および本文（NFCと改行のみの比較値）を照合する。複数の非空値が異なる項目があればconflicting_observationsで保留し、actorをunknownにする。観測は削除せず全IDと役割を保存する。矛盾しない場合は、parse statusがsucceeded、本文状態がpresent/empty、tripあり、UIDありの順に情報量を優先する。同等の情報量ではparse IDの大きい観測、続いてobservation IDの大きい観測を代表に選び、`best_available_observation`理由を記録する。

listing:

- linked掲載参照があればlisted。
- 未解決候補の掲載参照がある場合、article coverageがcompleteでない場合、またはその投稿自身の候補対応が保留ならunknown。
- 関係する掲載参照がなく、article coverage=completeかつ指定された全article parseがsucceededの場合だけnot_listed。coverage complete指定でもparseがpartialなら記事内の抽出欠落を考慮してunknown。

work_belonging:

- actor=target_authorかつlisting=listedならtarget。これは作品所属の機械的根拠で、main判定ではない。
- それ以外はunknown。未掲載作者投稿を別作品/雑談と推定しない。

post_kindは全件unknown、acceptanceは全件pendingで開始する。I4-Aではmain/title/bonus/correction/setting/notice/chat/readerの意味判定や採否を行わない。各軸に値・origin・理由を独立して保持する。actor/listing/workのI4-A規則結果はdeterministic由来、意味分類されないpost_kindとacceptanceはdefault由来である。rule versionと入力fingerprintはrunに保存し、各軸の根拠/理由は個別に保持する。

stable post IDがない原作観測も失わず観測単位の分類行として残す。stable IDがない掲載行は`stable_post_id_missing`理由でlinkedにせずheldとし、candidate/observation参照を保持する。

## 永続化と再実行

schema v4にauthor identity/alias、classification run、run/article mapping、post classification、source observation、listed occurrence、candidate referenceのテーブルを追加する。I1/I2/I3テーブルは変更・削除せず、既存parse/raw/match/decision行を保持する。新規workspaceは直接v4、既存v3はproject migrateの明示操作でv4へ移行する。未知schemaは拒否する。migrationは単一transactionで行う。

author identityは作成後に上書きしない。別alias構成は別identityとして保存する。同一identity設定の再作成はconfig fingerprintで再利用する。分類runのfingerprintにはproject、article/thread parse IDとparse fingerprint、article→match run対応と各runのfingerprint/rules revision、author identityの設定fingerprint、各候補の最新decision revision fingerprint、coverage値、I4-A rules versionを含める。同一fingerprintは既存runを返し、decision/parse/alias/rule変更は新runを作る。過去runとdecisionは保持する。

レビュー修正後のI4-A rules versionは`i4a-author-classification-2`とする。stable post ID欠落・active hold/adopt優先順位の修正を旧snapshotへ混在させず、同じ入力でも新しい規則版で別runとして保存する。

実装のrepositoryは各分類runのinputを一度のSQLite書込transactionに保存する。照合・作者分類はapplication serviceで行い、SQLite接続はrepositoryが所有する。MCPはserviceを呼ぶ薄い入口とする。

## MCP / CLI

- author_identity_create: exact trip aliases、label、configured_by、根拠を受け、identity ID/fingerprint/reusedを返す。
- author_identity_list: alias数を含むidentityをページングする。本文は含まない。
- classification_create: 上記明示inputを受けてrun ID/status/reusedと集計を返す。
- classification_run_get / classification_run_list: status、input fingerprint、規則版、要約、入力parse/run対応を返す。
- classification_posts: actor/listing/work/kind/acceptanceの任意filterとpageを提供する。本文は省略し、stable post ID・代表parse ID・observation ID・ordinalを返す。掲載記事・ordinal・listed ID・match run/candidateへの件数と逆参照はclassification_post_getでページングして読む。
- classification_post_get: 投稿1件のobservation/listing/candidate参照をページングして取得する。本文を返さずparsed_getに使えるparse IDとordinalを返す。
- describeに入力上限、rule version、各enumを掲載する。tool input schemaも可能なfilter enumを限定し、通常応答は既存60 KiB以内。
- CLIのproject migrateはschema v4を報告する。I4-A分類本体はcore serviceを通じて利用し、CLIに別実装を置かない。

## 検証と実証

架空SQLite fixtureでexact/multiple alias、UIDだけのunknown、同作者の別スレ同番号、他trip/reader/未掲載、重複掲載、観測trip/body矛盾、改行差だけの同一本文、partial parse、coverage状態、match candidateの代替候補、active adopt/reject/hold、selected runの取り違え、別project/不正ID、同入力再利用・parse/decision/identity変更時の別revisionを確認する。migration v3→v4は旧observation/match/decision/raw hash保持、rollback、再実行no-opを確認する。

実作品はSQLite backup APIでschema v3 DBを隔離コピーし、コピーだけをv4へmigrationする。原本DB/raw、稼働MCP/Tunnelを変更しない。指定された25原作parse、120記事parse、selected run 1–18/20–121、指定exact tripを使ってsnapshotを作り、target/other/unknown、unique listed posts、重複掲載、未掲載target-author、heldの件数だけを照合する。本文、trip値、raw HTML、秘密をreport/Gitへ出力しない。

## I4-B/I5との境界

I4-Bは外部Agentの構造化分類task/result、schema validation、cache、必要な前後文脈を追加できる。I5はepisode構成、訂正・補足、採否、exportを扱う。いずれもI4-Aのdeterministic snapshotと原本を上書きしない。

## TaskHub #321 schema v7 extension

分類runの`article_parse_ids`と`selected_match_run_ids`、I5-A curationの`article_order`は同じ上限1,000件に揃えた。thread parse上限50、検索ページ上限、MCP 60 KiB応答上限は維持する。900件単位でSQL ID照会を分割し、SQLiteの999 bind parameter環境でも1,000記事の分類を処理する。

作者identityにはtrip aliasを保ったまま、`provider=shitaraba`・完全一致board_key・`★`で終わる完全一致cap名・観測根拠を持つcap aliasを追加できる。cap aliasは全観測でtripが欠損している場合に限りname/provider/board_keyの完全一致で適用する。非空の別tripは従来trip判定に進み、同名コテや別boardの同名は一致しない。TaskHub #321の実データ調査ではtripなしの`michi★`観測を確認できたboard scopeだけを設定した。schema v6→v7の加算migrationは新しいcap alias表だけを追加し、既存identity・classification/semantic/curation snapshotを更新しない。
