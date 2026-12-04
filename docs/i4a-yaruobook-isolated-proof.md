# I4-A やる夫BOOK隔離実証

確認日: 2026-12-04
実装: `i4a-author-classification-1`
対象project: `238c48bc-3445-47ab-ac44-416f88d3c9a1`

## 手順と境界

- 稼働MCPのproject workspace DBをSQLite backup APIで一時領域へ複製し、複製だけをschema v3からv4へmigrationした。
- 元DBはSQLite `mode=ro` / `query_only`で開いた。実作品DBのI3主要行数は解析150、原作投稿観測26,987、掲載投稿8,437、match run 121、candidate 76,281、decision 0で前後一致した。元schemaはv3のまま、integrity checkは前後`ok`。
- DBに記録された148 raw artifactすべてについて、内容SHA-256とsizeを前後に照合し一致した。原本・raw・稼働MCP/Tunnelは変更していない。隔離コピーと一時ファイルは検証終了時に破棄した。
- exact trip aliasはユーザー指定値をコードへ渡したが、値自体はGit・ログ・本記録に含めない。本文、HTML、ローカルパスも出力しない。

## 明示入力と結果

- 原作thread parse 25件: 5–27、148、150。観測26,987投稿。
- 記事parse 120件: 2、29–147。全件succeeded、掲載8,437行。
- selected match run 120件: 1–18、20–121。失敗初回のrun 19は使用しない。
- article coverageは明示的に`complete`。分類runは1件作成され、同じ入力の再実行では同一snapshotを再利用した。
- statusは`partial`。parse 150のCP932 fallbackに由来するpartial状態を保った。
- 120記事を含むclassification run応答は29,663 bytesで、MCP上限61,440 bytes以内だった。応答は本文を含めない。

| 集計 | 件数 |
|---|---:|
| 原作stable post / observation | 26,987 / 26,987 |
| target author | 8,733 |
| other author | 3 |
| unknown author | 18,251 |
| 掲載されたunique原作投稿 | 8,437 |
| 掲載occurrence | 8,437 |
| 重複掲載occurrence | 0 |
| complete coverage内の未掲載target-author投稿 | 296 |
| 保留掲載行 / 観測競合投稿 | 0 / 0 |
| unknown listing | 0 |

分類snapshotにはpost classification 26,987行、listed item 8,437行、選択run内candidate逆参照76,261行を保存した。掲載済みtarget-author投稿だけをwork membership `target`の暫定根拠とし、main等のpost kindは判定せず、採否はpendingである。未掲載target-author投稿296件のwork membershipはunknownのまま。

未掲載target-author投稿296件は、完全な指定scope内でexact tripにより識別されたunique stable postのうち、指定記事parseに掲載行がない件数である。I3時点の部分文字列検索数と掲載行数の差をそのまま採用した値ではない。記事集合外の作品資料・未取得threadについての網羅性は主張しない。

## 判定範囲

この実証はmigration、決定的exact-trip作者判定、unique matchに基づく掲載状態、逆参照、fingerprint再利用を実作品規模で確認した。未掲載作者投稿の別作品/雑談/訂正等の意味分類、I4-B Agent task、I5 episode・採否・exportは行っていない。
