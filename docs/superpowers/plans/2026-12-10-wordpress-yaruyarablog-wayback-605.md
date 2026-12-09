# 旧やるやらブログ Wayback WordPress adapter Implementation Plan

> **For agentic workers:** Use `superpowers:executing-plans` inline in the current checkout. Do not create a worktree or delegate. Steps use checkbox syntax.

**Goal:** 保存済みWayback HTMLから旧やるやらブログWordPress記事を、原記事identityと取得証跡を分けて既存の記事・投稿モデルへ解析する。

**Architecture:** 専用adapterがWayback capture URLを厳格に展開し、記事本文ルートだけから投稿を抽出する。既存FC2ブログの行形式header・post処理は共通helperへ移し、挙動を維持する。既存ParseServiceで保存済みfetchを再parseし、schemaは変更しない。

**Tech Stack:** Python 3.14、BeautifulSoup、既存AAArchive parsing/discovery/classification/curation service、pytest。

**Spec:** TaskHub #605と今回の依頼。

## Global Constraints

- 既存checkout `D:\weito\Documents\src\codexapp\AAArchive` とbranch `feature/wordpress-yaruyarablog-wayback-605`を使用する。
- サブエージェント・追加worktreeを使わず、main統合、本番DB変更、サービス再起動を行わない。
- 原本HTML、AA本文、実DB、Muse判定成果物を公開Gitへ追加・変更しない。
- 実証は隔離コピー/temporary DBで行い、元fetch/parse・既存分類・curationを保持する。
- 死活ドメインへ再取得せず、既存Muse検算済み成果物は所在をread-onlyで確認して再利用し、判定を再実行しない。
- 外伝30記事の本番登録、32話の登録、本編・悪の穴・NovelProductionへの書き込みを行わない。
- Python製品/テストの既存サイズ規約、Windows/PowerShell実行契約を維持する。

## Review Focus

- Wayback host・timestamp・modifier・元host・許可port・記事pathのどれかが偽装されたURLを拒否する。
- `.aa` / `#aa`本文に混ざるnav・SNS・広告・コメント・Wayback UIを投稿として保存しない。
- AAの空白・改行と掲載順を維持し、FC2行形式記事の既存header抽出結果を変えない。
- 旧unsupported parseをcache hitとして返さず、同じfetch/artifactから新adapterでparseする。
- 原記事canonical URL、Wayback fetch URL、取得日時を既存Article/Parse/Fetch record上で追跡できる。

---

### Task 1: WordPress Wayback adapterと隔離実証

**Files:**
- Create: `src/aaarchive/parsing/adapters/wordpress_yaruyarablog.py`
- Create: `tests/fixtures/wordpress_yaruyarablog_entry1.html`
- Create: `tests/fixtures/wordpress_yaruyarablog_entry29.html`
- Create: `tests/test_wordpress_yaruyarablog_adapter.py`
- Modify: `src/aaarchive/parsing/post.py`
- Modify: `src/aaarchive/parsing/adapters/fc2_yaruyarablog.py`
- Modify: `src/aaarchive/parsing/registry.py`
- Modify: `tests/test_parsing_service.py`

**Interfaces:**
- Consumes: `AdapterContext`, existing `ParseService`, `ArticleObservation`, `PostObservation`, `ParseRepository`。
- Produces: `WordPressYaruyarablogAdapter`（`adapter_id="wordpress_yaruyarablog"`、Wayback article URLのみ認識）。

- [x] Adapter testで通常/id_ Wayback URL、元URLの`:80`有無、spoof host/port/path、旧WordPressの両本文layout、AA空白・改行・投稿日・順序、nav/comment/UI除外を固定し、REDを確認する。
- [x] `post.py`へ既存FC2 line-header/post分割を共通helperとして移し、FC2 adapterをhelper呼び出しへ置換する。既存テストで同一結果を確認する。
- [x] 厳格unwrap、元URLcanonical identity、2 layoutの本文境界、関連記事本文の除外を実装し、adapterテストをGREENにする。
- [x] RegistryとParseService regressionを追加し、旧unsupported parseを保存済みfetchから再利用せず新adapterでparseすることを確認する。
- [x] 指定SHAの実HTMLをread-onlyで抽出し、第1話42件（番号2〜54の間に欠番があり、末尾は54→53の掲載順）と第29話36件を確認する。隔離DBで第1話の番号/日時照合→classification→curation作成まで実行し、元DBに差分がないことを確認する。
- [x] Muse検算済み成果物をread-onlyで探索したが、AAArchive workspace内では所在未確認。内容の再判定や本番登録はしていない。
- [x] 旧『悪の穴』HTMLは同じhost/path・DOM形式への適用可能性だけをread-onlyで確認する。新parseやmatch/分類/curationは作成しない。
- [x] FC2/したらば関連と全回帰、lint、format、mypy、コードサイズ、`git diff --check`を実行し、変更をcommitする。
