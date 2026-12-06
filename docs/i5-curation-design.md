# I5-A 構成・訂正・採否の基盤

状態: 実装契約。schema v6に、I4-A/Bと原本を変更しない作品構成snapshotとrevision付き編集を追加する。外部Agentが意味判断し、AAArchiveは参照・構造・入力整合性を検証して保存する。

## 目的と境界

- 明示したI4-A classification run、同run内の選択semantic result集合、順序根拠付きarticle parse列からcurationを作成する。
- I4-A classificationとI4-B task/result、parse/rawは正本のまま保持する。curationはその入力fingerprintを持つ別の派生正本である。I6のexport、LLM呼出し、話内容の自動推定は含めない。
- snapshot入力、初期seed構成、現在のepisode/item、編集revisionを分ける。同一fingerprintのcreateは既存状態を再利用し、過去のrevisionを初期化しない。
- I4-A/runのpartial、article coverage、held/unknown、semantic resultの未提出・unknown・競合をcuration status/diagnosticsへ伝える。

## Schema v6

`project migrate`はv5からv6を一transactionで追加する。既存v1–v5のmigration経路は最新schemaへ進む。rollbackではDDLと`user_version`の変更を取り消し、v6再実行は整合性検査後no-opとする。新workspaceはv6。

- `curation_runs`: project/run、入力fingerprint・JSON、rules version、source status/coverage/held summary、現在revision。
- `curation_episodes`: 1記事1暫定episodeの初期seedと現在のtitle/order、order state (`confirmed|provisional|unknown`)、保存目次またはagent指定のorder evidence。
- `curation_episode_articles`: episodeと記事parseの現在の多対一対応。記事統合/分割後も各記事の順序根拠を維持する。
- `curation_items`: 掲載occurrence・未掲載候補・held診断の参照、stable post/selected observation/parse/ordinal/listed ID/semantic result IDs、episode配置、本文/補足section、role、acceptance、順序、body digest、Unicode span設定。本文を複製しない。
- episode/item読取はreason code、選択match evidence、selected/alternative候補のID・役割・機械状態・根拠を本文なしで返す。held listingも候補元を辿れる。
- `curation_item_spans`: 本文のUnicode code point半開区間 `[start,end)`。空配列は全文採用。全spanは同一本文digestに束縛し、範囲外・逆順・重複を拒否する。
- `curation_relations`: source/target itemまたはepisode、`correction|supplement|duplicate|intro_reference`、理由/evidence、`pending|applied|rejected`。適用訂正はtarget digestと範囲を固定し、source本文参照または明示置換文字列を使う。置換文字列だけは編集データとして保存する。
- `curation_author_overrides`: classification post/stable post/selected observation/body digestに限定されたactor overlay、同一run内のevidence observation参照、理由、actor provenanceとrevision。I4-A値は不変。参照本文・観測が変わればstaleとして適用しない。
- `curation_revisions`: base revision、request fingerprint、actor、操作数とsummary。batchの操作と有効値更新はtransactionで一括し、同じfingerprint再送は既存revisionを返す。古いbase revisionは拒否する。

上限はcuration作成のarticle parse 200件・semantic result ID 10,000件、記事順根拠150文字、revision内operation 200件・1 bulk operationあたりitem ID 10,000件、一覧page 100件、本文chunk 12,000 Unicode文字。CLI/MCP応答はUTF-8 JSONで60 KiB以内にし、ページ要素または本文chunkを縮小した場合は実返却件数・next offset・chunk長を合わせて返す。

I4-Aのclassification postのactorと、curation上の有効actor overrideを別々に返す。UID単独の推定、trip alias全体への昇格を行わない。overrideは明示post単位のみ。

## Seedと有効構成

`curation_create`はclassification runの全article parseを、入力の明示順で一対一に受ける。各行にはorder state、根拠文、必要なら保存済み`aggregate_index_entries.id`を含める。parse ID順・取得順を正しい話順と見なさない。目次/Agentによる根拠が弱い順序は`provisional`または`unknown`で保持する。

各記事の全`classification_listed_items`はoccurrence単位でseedする。選択matched evidence、stable post、代表observation、listed ID/ordinalを保持する。target_authorかつ一意なselected linked evidenceのみ暫定candidateとして使え、初期acceptanceは`pending`、roleは`candidate`。other/reader/unknown、conflict、held、観測欠落は自動採用せず診断として保持する。post kind `unknown`でも上記candidateを作れる。1つのstable postが複数の記事にある場合もoccurrenceを統合せず、複数episodeに本文採用するには明示reference操作が要る。

同じrunのtarget_authorかつ`not_listed`のclassification postは未割当candidateとして参照する。記事本文にない投稿の作品所属/kind/採否はunknown/pendingのままとし、雑談・告知等を自動除外しない。coverageがpartial/unknownなら「未掲載」の完全性を断定しない。

## Editsとprojection

`curation_apply`のoperation固有の入力エラーは0始まりのoperation index、1始まりの操作番号、既知のtype、具体的な検証理由を含む。batch全体（空operation列、上限超過、revision競合等）のエラーにはoperation indexを付けない。MCPは予測可能な`InputValidationError`をtool error本文で返し、予期しない内部例外はSDKの汎用エラー処理に任せる。先行operationの書込みを含めtransaction rollbackとrevision不変を保つ。

`evidence_observation_ids`は最大50件の正の整数配列で、同じclassification runの原作thread parseに属するobservationだけを受け付ける。重複は最初に現れた順で除去して保存する。`relation_add`は空配列を許容し、`relation_update`と`author_override`は1件以上を要求する。その他のID配列は重複を拒否する。

literal correctionの`replacement_text`は最大12,000文字で、先頭・末尾の空白、全角空白、tab、改行を入力どおり保存してprojectionへ反映する。空文字と空白だけの文字列は引き続き拒否し、`reason`などの通常テキストは既存のtrim動作を使う。request fingerprintとrevision operation履歴は送信されたoperationを基にし、evidence IDの重複も履歴に残る。同じ要求を再送すると既存revisionを再利用する。

`curation_apply`は`expected_revision`、actor label、最大200操作を受ける。operationの形を事前確認し、revision競合確認後のDB依存validationと各operation適用は同一transaction内で行う。全operation成功時にrevisionと操作を一括commitし、途中失敗は先行operationを含めrollbackする。最大10,000個のitem IDをひとつのbulk操作へ渡せる。主な操作はepisode create/update/reorder、item move/add-unlisted/reorder/role/section/acceptance、記事内candidate一括採否、Unicode span設定、関係追加・更新・状態変更、scoped author overrideである。除外は行の削除ではなく`excluded`で表現する。記事candidateのbulk採用は記事単位で選べ、個々の掲載8千件を必須にしない。bulk操作の対象はseed eligibilityが`candidate`で、現在の`acceptance=pending`かつ`role=candidate`の掲載行に限る。既に個別判断された行は`items_update`で明示変更する。対象0件は明確なvalidation診断を返す。

編集operationは未知keyを拒否し、以下のfield契約を使う。各操作の`reason`/`evidence`は意味上必要な場合に必須とし、IDsは当該curation内で再検証する。

| operation | fields |
|---|---|
| `items_update` | `item_ids`, `acceptance`, `role`, `section`, `reason` |
| `article_candidates_update` | `article_parse_id`, `acceptance`, `role`, `section`, `reason` |
| `items_move` | `item_ids`, `episode_id`, `section`, `role`, `acceptance`, `reason`, `reference_reason` |
| `items_reorder` | `episode_id`, `section`, `item_ids`（列挙IDがそのsection内の対象全件） |
| `episode_create` / `episode_update` | `title`, `episode_order`, `order_state`, `order_source`, `evidence`; updateは`episode_id` |
| `episodes_reorder` | `episode_ids`, `order_state`, `order_source`, `evidence` |
| `episode_split` / `episode_merge` | splitは`source_episode_id`とitem/article ID集合、新episodeのtitle/order根拠; mergeはsource/target episodeとreason |
| `item_add_unlisted` | `classification_post_id`, optional `episode_id`, `body_sha256`, `section`, `role` |
| `item_spans_set` | `item_id`, `body_sha256`, 0個以上の順序付き`spans[{start_cp,end_cp}]` |
| `relation_add` | source item、target itemまたはepisode、`correction|supplement|duplicate|intro_reference`、status/reason/evidence IDs; correctionはtarget digest/spanとsource bodyまたはliteral replacement |
| `relation_update` | pending correctionの`relation_id`, target digest/span, replacement kind/text, reason, 1件以上の追加evidence IDs |
| `relation_status` | `relation_id`, `pending|applied|rejected` |
| `author_override` | `classification_post_id`, `target_author|other_author|unknown`, body digest、evidence observation IDs、reason、optional actor label |

`items_update`の`included`はactive episodeと`main|supplement` sectionを要求する。`item_spans_set`の空span集合は全文、非空集合は各Unicode半開spanの順に連結する。適用済み訂正を含むtargetのspan集合は、各訂正範囲全体を含む必要がある。範囲を外す場合は同batchの先行操作で訂正を`pending`または`rejected`へ戻す。relationの適用/状態変更は対象scope、digest/span、重複訂正をtransaction内で検証する。

`relation_update`は既存の`pending` correctionに範囲・置換・理由と追加evidenceを記録する。追加evidenceは元のevidenceと結合し、重複IDを除いた上でscope検証する。初回追加と更新の入力は不変revision operationに残る。`relation_status`単独で未完成correctionを`applied`にはできず、更新後に同じbatchの後続操作として適用する。適用済み/棄却済みrelationは`relation_update`で上書きしない。別sourceからのrelation追加は維持する。

同一stable postを異なるepisodeでincludedにする場合、投稿単位の`intro_reference`関係と`role=reference`を必要とする。article一括採否と個別採否の両方で検証し、通常候補の重複転載を二話へ黙って採用しない。

全話projectionとitem一覧は同じ安定順序を使う。active episodeは明示`episode_order`昇順、NULLまたは`order_state=unknown`のepisodeは後方、episode未割当itemは最後にする。同順位はepisode ID、sectionは`main`→`supplement`→`none`、各section内は`item_order`とitem IDで安定化する。projection itemは`episode_order`と`order_state`を返し、順序根拠を確認できる。ページングはこの順序に対して安定する。

本文sectionとsupplement sectionは独立順序を持ち、projectionではsupplementを常に本文後へ出す。番外編は独立episodeにでき、機械的にsupplementへ移さない。投稿の別episodeへの複数掲載は`intro_reference`等の明示関係を必要とする。order未確定はepisode一覧・projectionで明示する。

訂正は関係のまま保持し、本文原本を更新しない。適用時にtarget/source digestと範囲を検証し、同じtarget範囲への重複/競合訂正を拒否する。訂正予告は`pending`のまま。read projectionはincluded本文参照、選択span、適用訂正の順序、補足末尾順、採否を検証できる。全文exportはI6。

## 操作契約

MCPとcore serviceは次の操作を提供する。request/responseは本文を既定で省き、本文は対象parse/ordinal/offset/長さ/digestを返して`parsed_get(limit=1)`で取得できる。必要なepisode/item body chunkを明示要求した場合は1 itemのみを最大12,000 Unicode文字で返す。

| 操作 | 入力/上限 | 動作 |
|---|---|---|
| `curation_create` | run ID、semantic result IDs 10,000以下、順序付きarticle parse 200以下 | scope/fingerprint検証、seed作成または再利用 |
| `curation_list/get` | page最大100、ID指定 | run状態、revision、source coverage、入力fingerprint |
| `episode_list/get` | page最大100、episode ID、item page最大100 | title/order、本文/補足順、採否、出典逆参照、stale/held診断 |
| `curation_candidates` | page最大100、actor/listing/work/kind/acceptance/eligibility filter | 未割当、held、pendingを本文なしで取得 |
| `curation_reviews` | page最大100、kind/status/relation type/classification post filter | 訂正・補足・重複・導入参照とpost限定author overrideの状態・根拠・staleを取得 |
| `curation_apply` | base revision、actor、operations 200 | atomic/idempotent batch編集 |
| `curation_projection` | episode/page、item page 100 | 現行有効配置と本文/補足の順序、適用訂正を返す |
| `curation_progress` | curation ID | candidate/included/excluded/pending/held、未確定順、stale、訂正診断の集計 |

CLIは同じcore serviceを利用し、create/applyはUTF-8 JSON fileから入力を受ける。作成JSONは`classification_run_id`、`semantic_result_ids`、全articleを覆う`article_order`、optional `actor_label`。編集JSONは`curation_run_id`、`expected_revision`、`actor_label`、`operations`。記事順evidenceは1件150文字まで。CLIの一覧/projectionも60 KiB以内で要素/本文chunkを調整し、返却件数とcontinuationを更新する。

旧revision、別project/run、他scopeのpost/observation/semantic result、無効span/digest/evidence、未知operationを拒否する。responseは60 KiB以内へページを縮小し、連続offsetを返す。編集APIは単一操作もbatchも同じrevision契約を使う。

## I5-Aの実作品隔離受入条件

project `238c48bc-3445-47ab-ac44-416f88d3c9a1`のschema5 DBをSQLite backup APIで隔離し、rawは必要分のみhash照合して隔離先へ参照可能にする。I4-A run1 fingerprint、25 thread parse、120 article parse、match run 1–18/20–121、 semantic result 1–296を明示入力にする。期待seedは120 episode、8437 listed occurrence、296 unassigned target-author candidate。入力の目次順根拠が足りない項目は仮順/未確定のまま示す。parse150 partialとrun partialを伝播する。

作者例外はparse27 ordinal 1/2の該当post 2件に限り、ordinal10/ID22010の同一UID作者申告観測をevidenceにしたcuration overlayとして試す。I4-A値/semantic resultは変更しない。意味分類結果87/96/93/161/176/229は参照・診断の例に限り、話やspanを推測で確定しない。実証はSQLite backup上だけで行い、本文/trip/raw/DB内容をGit・報告へ含めない。

実証結果は[隔離受入記録](i5a-yaruobook-isolated-proof.md)を参照。保存目次120件の明示順を全記事へ一対一に対応づけてseedし、partial parse/run状態を保持した。移行前後の34既存テーブル285,636行を照合し、内容digestは一致した。隔離copyでmigration、120 episode/8,437掲載occurrence/296未掲載対象作者候補のseed、同一入力再利用、ページング、post限定2件のauthor overrideと未割当候補化を確認した。原本DBと稼働MCP/Tunnelは変更していない。
