# I3-C やる夫BOOK実運用 closeout

確認日: 2026-12-04

状態: ChatGPTから稼働中AAArchive MCPを使った実運用確認済み。設計文書全体の承認状態は変更しない。

## 対象と取得・解析

- project ID: 238c48bc-3445-47ab-ac44-416f88d3c9a1
- 実運用確認時のmain: bc89ba3c4bb668fd8e0695de6d0c71ad0139b1b5
- 原作thread parse: 5–27、148、150の計25件、観測投稿26,987件。
- parse 150はCP932 fallback警告を伴うpartialで、2,987件を保持した。partial状態は成功扱いに置き換えず、照合対象として保持した。
- やる夫BOOK記事parse: 2、29–147の計120件、掲載投稿8,437件。

## 照合受入

- 採用した照合run: 1–18、20–121。run 19はparse 46の失敗した初回処理として除外し、run 20による再照合を使用した。
- 各記事の掲載行8,437件すべてにちょうど1件のmechanical matched候補がある。matched候補なし・複数matched候補は0件。
- 選択matched候補に保存された矛盾証拠は0件。候補の代表観測と証拠内の観測が同じ安定post IDに解決し、指定した原作parse集合内にあることをread-only DB照合で確認した。
- match candidateテーブルには代替候補としてconflict 67,689件、ambiguous 135件がある。これらは各掲載行の唯一のmatched候補とは別の候補記録である。記事単位の照合結果はambiguous 0、unmatched 0。
- 掲載投稿の対応は8,437件の別々の安定post IDに解決し、今回の選択run集合では同じ安定post IDへの重複掲載は0件だった。

## 作者検索と解釈上の制約

- ChatGPTのtrip_contains部分文字列検索は8,733件を返した。
- 8,733と掲載投稿8,437の差296は、未掲載作者投稿数を意味しない。部分文字列検索と掲載集合の違いを含むため、作者識別・作品所属・掲載状態はI4-Aの独立した分類snapshotで別々に算出する。
- 本記録は指定された25 thread parseと120 article parseの範囲に限る。未取得範囲や別資料まで含む全作品の完全性を表明しない。

原作本文、記事本文、生HTML、認証情報はこの記録に含めない。照合run・parse記録・match decisionは既存I3 DBに保存され、I4-A snapshotはschema v4の別レコードとして追加する。
