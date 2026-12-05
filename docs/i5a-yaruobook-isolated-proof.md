# I5-A やる夫BOOK隔離受入記録

更新: 2026-12-05

この記録は実作品workspaceをSQLite Backup APIで隔離コピーし、schema v5からv6へ移行してI5-Aを検証した集計である。稼働中MCP/Tunnel、本番DB、raw、原作取得結果には書き込まず、再取得もしていない。保存済みDBの解析済み行だけを使用し、作品本文、trip値、UID値は記録しない。

## 入力と移行

- 対象は既存I4-A run 1、25 thread parse（5–27, 148, 150）、120 article parse（2, 29–147）、match run 1–18/20–121、semantic result 1–296。
- 分類run fingerprintは入力指定値と一致。parse 150のCP932 fallback警告に由来する`partial`はcuration runへ保持された。
- parse 3の保存目次120項目は記事URLと全120 article parseへ一対一に対応した。目次順を`saved_index`根拠として利用し、先頭がarticle parse 147、末尾がparse 2であることを確認した。取得ID順を代用していない。
- SQLite backup上でschema 5から6へ移行した。移行前後に既存34テーブル285,636行の内容digestが一致し、I1–I4-Bの既存データとsemantic resultは保持された。移行後の`integrity_check`は`ok`、`foreign_key_check`は0件。12 curation関連表はseed前に空で、再migrationはno-opだった。

## Seedと隔離編集

- curation入力は1回目に作成され、同一入力の2回目は既存runを再利用した。seed結果は120 episode、8,437掲載occurrence、未掲載の対象作者候補296件、合計8,733 seed item。未掲載候補は本文なしの参照として保持した。
- 記事掲載行は8437件すべて一意なselected match参照としてseedされ、held/ambiguous listingは0件。curation source statusは`partial`で、記事coverageは`complete`。
- `#167`の別tripだったclassification post 22001/22002はI4-A値を変更せず、同thread内の作者申告観測（classification post 22010）を根拠とするpost限定author overrideを隔離copyで一括追加した。変更対象はその2投稿だけで、理由/evidence/actor/revisionを保存した。override後の対象作者・未掲載候補は298件、revisionは1、既存semantic result 1–296は不変。実UIDや原文は出力していない。
- episodeとcandidateは安定offsetでページングできた。episode pageは100件+20件、未掲載候補は100件+100件+98件となり、総数・次offsetが一致した。
- 規則は記事順と明示したauthor overlayの検証に限定した。意味分類結果を使った本編採否、本文span、訂正、補足、各記事の最終話構成は確定していない。個別作品の意味判断を隔離実証で代行していない。

## 照合結果

元DBはbackup前後のSHA-256が一致し、DBファイルとrawの変更・再取得はない。隔離copy以外にI5-Aのsnapshotや編集を作成していない。全テーブル内容digest、行数、Integrity/FK確認、ページング結果は受入実行ログに記録した。I6 exportは未実装・未検証。
