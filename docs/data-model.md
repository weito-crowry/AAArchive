# データモデル・入出力仕様

状態: DRAFT / 論理モデル初版。I4-A schema v4、I4-B schema v5、I5-A schema v6、TaskHub #321 schema v7の物理実装は追加済み。この文書は他の未実装領域も含み、全体の承認状態を表さない。

## 1. 正本と派生情報

| 情報 | 正本 | 派生/更新方法 |
|---|---|---|
| 取得時のレスポンス | 原本バイトファイル＋取得記録 | 再取得は別の取得記録、同一内容は共有可 |
| 原作の投稿 | 原本参照つき解析レコード | 原本から再解析、解析版を識別 |
| まとめの掲載情報 | 取得したまとめ記事＋解析レコード | 原作の代替正本ではない |
| 照合・作者識別 | I3判断とI4-A snapshot | 新証拠で候補更新。I4-AはI3判断を変更しない |
| Agent意味分類 | I4-B immutable task/result | I4-Aと原本を変更せず、別profile/rubric/contextを保持 |
| 作品構成・手動修正 | SQLiteのI5整理・編集記録 | 自動候補と手動修正を分離 |
| 全文検索、fingerprint | 派生索引・fingerprint | 再構築可能 |
| JSON/HTML等 | 確定した入力集合からの出力 | 再生成可能 |

原本と編集済み作品データの正本は目的が異なる。JSONは外部出力や構造化操作入力として用い、工程ごとの編集済みJSONを並列正本にしない。SQLiteの喪失時、原本から解析情報は再構築できるが、人間の編集判断は別途バックアップがなければ復元できない。

## 2. ワークスペース

```text
workspace/
  archive.sqlite3
  raw/
    <sha256>.bin
  exports/
  reports/
```

初期は1作品1ワークスペースとする。DBのprojectレコードに作品を保持し、将来必要なら作品横断の共有化を検討する。取得内容はsha256で参照する。原本パスはworkspace相対で解決する。取得記録のURLと内容hashを保持し、再取得差分を識別する。原本ファイルを完全に保存してからDB参照を作る。保存失敗時に参照先のない成功レコードを作らない。孤立ファイルは自動削除しない。バックアップはDBと参照原本を含む。

## 3. 論理エンティティ

| エンティティ | 主な属性・関係 |
|---|---|
| Project | project_id、作品名、別名、設定 |
| SourceSeed | project_id、入力URL、種別、指定順、追加ヒント |
| FetchRecord | fetch_id、requested/final URL、日時、HTTP status、headersの必要部分、content hash、encoding hint、状態 |
| RawArtifact | sha256、size、相対パス、media type |
| ParseRecord | fetch_id、adapter/version、結果、警告、解析入力指紋 |
| Board | provider、board_key、canonical URL |
| Thread | board_id、thread_key、タイトル、canonical URL、開始日時候補 |
| Post | thread_id、原作レス番号、安定ID |
| PostObservation | post_id、parse_id、原本内位置、元ヘッダ、名前、trip、email、日時原表記/解析値、uid、本文、抽出警告 |
| PostReference | 参照元、参照表記、参照先候補、解決状態 |
| AggregateArticle | site、記事識別子、URL、タイトル、目次順候補 |
| ListedPost | article_id、parse_id、掲載順、元レス番号等（nullable）、本文、原作リンク候補 |
| DiscoveryCandidate | project_id、URL/board/thread候補、探索証拠、状態 |
| MatchCandidate | listed_post_id、post_observation_id、照合根拠、評価、状態 |
| AuthorIdentity / Alias | project_id、指定者と根拠、exact trip alias、将来拡張用の適用期間・scope列 |
| ClassificationRun | 明示parse/run集合、作者identity、coverage、規則版、入力fingerprint、状態と集計 |
| PostClassification | stable post IDまたは観測IDごとに分離したactor/listing/work/kind/acceptance、各由来・理由 |
| ClassificationListedItem | article parse/掲載ordinal/listed ID/match run/candidateと、選択観測への逆参照 |
| ClassificationObservation | 投稿を構成する全観測IDと代表/alternate/conflictingの役割・選択理由 |
| Episode | project_id、安定ID、タイトル、作品内順序、元記事対応 |
| EpisodePost | episode_id、post_id、掲載位置、役割、採否、決定根拠 |
| CorrectionRelation | 訂正/補足投稿、対象投稿・話、関係種別、根拠、適用状態 |
| ManualOverride | 対象、変更内容、根拠、revision、作成日時 |
| StageResult | 工程、対象ID、入力指紋、実装/規則version、状態、結果参照、診断 |
| ExportRecord | 出力版、入力集合の識別、形式、件数、状態、出力先 |

ParseRecordに紐づく観測値は同じレスの再取得・別URL取得で異なり得る。初期版では既存観測を上書きせず、利用対象を明示する。競合時の採用規則を解析器都合で固定しない。実装は必要なテーブルから追加する。

### I4-A schema v4の分類snapshot

I1 raw artifact、I2 parse observation、I3 match candidate/decisionは正本のまま保持する。schema v4では`author_identities`/`author_identity_aliases`、`classification_runs`/`classification_run_articles`、`post_classifications`、`classification_post_observations`、`classification_listed_items`、`classification_listed_candidates`を追加した。schema v3からの明示migrationは旧観測・判断を更新/削除しない。

作者判定は指定されたexact trip aliasのみで行い、UIDだけでは作者を確定しない。stable post IDで複数観測をまとめ、記事ごとの掲載行は別々に保持する。観測間のtrip/本文等の矛盾、match evidence不整合、複数matched候補、判断との矛盾はunknown/heldとして根拠と参照を保存する。

actor、listing、work membership、post kind、acceptanceは独立した状態・origin・reasonを持つ。掲載されたtarget author投稿は`work=target`の根拠付き暫定対応になるが、mainとは分類しない。未掲載作者投稿のwork/kind/acceptanceはunknown/unknown/pendingとする。article coverageがcompleteで、指定された全article parseがsucceededし、矛盾候補がない場合だけ`not_listed`を確定できる。partial parseが残る場合は抽出漏れを考慮しlistingをunknownにする。snapshotは既存I3の採用・棄却・保留判断を代替せず、同一fingerprintのrunを再利用する。

### I4-B schema v5のsemantic task/result

schema v5はI4-Aのclassification run/postを変更せず、`semantic_tasks`、`semantic_task_context`、`semantic_results`を追加する。taskは明示post単位でI4-A snapshot fingerprint、代表観測、ordinal前後context、body digest、window、rubric、Agent profileを識別する。task DBには原本文をコピーせず、既存観測を参照する。取得時に参照本文digestを再検証する。

resultはtaskごと1件のimmutable分類としてwork belongingとpost kind、それぞれの理由、task内 evidence refs、confidence/hold、Agent provenanceを保持する。I4-Aのactor/listing/work/kind/acceptance値とは並存し、I4-Aへ反映しない。task未提出と、unknownを含むresult提出済み状態は別に扱う。同条件はfingerprintで再利用し、異なるresultを同一taskへ上書きしない。I5は利用するresult集合を明示選択する。詳細は[I4-B意味分類契約](i4b-semantic-classification-design.md)。

### I5-A schema v6の作品構成curation

v6は既存v5を保持し、`curation_runs`、明示result集合、`curation_episodes`、記事対応、immutable seedと候補参照、現在の`curation_items`、Unicode body spans、訂正/補足等のrelations、post単位author override、revision履歴を追加する。初期seedと現在編集状態を分ける一方、全snapshot複製や汎用event streamは持たない。

curation fingerprintはproject/run fingerprint、選択semantic result fingerprint集合、記事parse fingerprint・明示順・順序根拠、規則版を識別する。同じ入力は既存curationを再利用し、revisionを巻き戻さない。各記事を1暫定episodeとし、各掲載行をstable post/選択観測/listed ID/ordinal/照合候補へ逆参照する。原作本文は格納せずdigestとparse/ordinal参照のみを持つ。未掲載target-authorは別のunassigned itemとして保存し、所属episodeと採否は未知/pendingとする。

section（main/supplement/none）、role、acceptance（included/excluded/pending）は別軸である。補足sectionはprojection時に本文の後へ配置する。複合レスの採用範囲は保存本文のUnicode code point半開区間としてdigestに束縛する。訂正はsource/target、evidence、status、target digest/spanとsource-body参照または明示literalを保持し、原作観測を更新しない。作者overrideは特定postと選択観測・body digest・同run evidenceに限定し、I4-A値と併存する。入力が変化したoverride/relation/body参照はprojectionでstaleとして示す。編集はbase revision/fingerprint付きでatomicに保存し、同一再送を再利用、古いbase revisionを拒否する。操作上限・状態・APIは[I5-A設計](i5-curation-design.md)。

### TaskHub #321 schema v7の入力上限と正式cap alias

I4-Aの`article_parse_ids`/`selected_match_run_ids`とI5-Aの`article_order`は共通で最大1,000件。原作thread parseは引き続き最大50件、ページング・60 KiB応答上限も維持する。分類repositoryはSQLiteの旧来999 bind parameter上限を下回る900件単位でID照会を分割する。

`author_identity_cap_aliases`はidentityに不変の正式cap aliasを追加する。aliasにはprovider=`shitaraba`、完全一致board_key、完全一致cap名（`★`終端）、根拠を保存する。作者判定は全観測のtripが欠損している場合だけ、name/provider/board_keyを完全一致で照合する。tripがあれば従来trip alias判定が優先され、通常コテ、別板同名、異なるtripはcap aliasでは対象作者にならない。v6からv7への加算migrationは既存分類・semantic・curation snapshotを更新しない。

## 4. 識別・順序

- Threadの同一性: provider + board_key + thread_key。したらばの過去ログ・現行閲覧URL・末尾範囲指定等が同一スレッドを表す場合は同じ識別へ解決する。異なる掲示板・別スレッドは分離する。内部PKは外部識別とは別。
- Postの同一性: thread識別 + 原作レス番号。本文hash、トリップ、投稿IDは照合証拠であって単独の恒久IDではない。番号不明・重複衝突は観測を保留し、勝手な採番をしない。
- ListedPostは記事・解析版・掲載位置で識別する。掲載レス番号の再利用や並べ替えを許容する。
- 投稿時刻は原表記を必ず保存する。解析値はoffset付きに正規化する。掲示板の時刻仕様が判明している場合のみtimezoneを適用し、不明値を確定しない。
- 物語順と投稿順を区別する。スレッド順、原作内レス順、エピソード順、エピソード内掲載順を混同しない。エピソードは非連続な投稿集合や複数スレッドを持てる。同じ原作投稿を複数話の導入/補足に参照できる。

## 5. 判定状態

作者判定: target_author / other / unknown。
作品所属: target / other_work / unrelated / unknown。
種別: main / title / bonus / correction / setting / notice / chat / reader / unknown。
照合: matched / ambiguous / unmatched / conflict。
採否: included / excluded / pending。採否は利用目的に応じる。例えば設定補足は作品資料として保持しつつ本編出力から外せる。
分類各軸の由来: deterministic / model / human / default。I4-Aではactor/listing/workはdeterministic、post kind/acceptanceはdefault。根拠と規則版、作成日時を保持する。
処理: pending / running / succeeded / partial / failed / cancelled。中断したrunningは再開時に保存済み結果を確認し、未完了対象を再処理する。

自動結果と手動修正は別々に保存し、有効値は対象revisionに対する手動修正を優先する。再解析で対象の同一性や内容が変化した場合は古い修正を黙って別投稿に適用しない。適用不能を報告する。

## 6. エクスポート

初期はUTF-8 JSON、schema_version付き。作品メタ情報、エピソード構成、採用原作投稿、補足/訂正参照、原本URLとhash、判定・欠落の概要を保持する。下流が再度HTML解析や作者抽出を必要としない内容とする。本文はAAの改行・空白を保持する。未確認のまとめ由来データを含める場合はoriginとverification状態を明示する。通常の出力は採用投稿だけを本文集合に含め、除外/保留は参照付き診断として別に出す。作業用の全投稿出力も可能にする。

旧viewer形式（meta/selection/items）は互換エクスポーターとする。旧thread_id#numberと安定IDの対応を記録する。include=falseを下流本文として誤出力しない。旧形式の受入は実際のサンプルを用いて検証する。旧JSONに存在しない出典情報を推測で補わない。

公開するJSON Schema、サンプル、必須/任意属性、互換方針は実装前に小さなfixtureと併せて確定する。
