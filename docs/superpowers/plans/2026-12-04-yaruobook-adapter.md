# やる夫BOOK I2 adapter 実装計画

> **実装方法:** 現在のcheckoutで単一エージェントが順次実装する。追加worktree、subagent、main統合は行わない。

**Goal:** 保存済みやる夫BOOKの個別記事とカテゴリ作品一覧を既存I2共通型へ解析する。

**Architecture:** `?p=`個別記事と`?cat=`一覧を既存`AggregateIndexEntry`、`ArticleObservation`、`PostObservation`、`SourceLinkCandidate`へ写像するサイト固有adapterを追加し、default registryへ登録する。I1取得、ParseService、repositoryは変更しない。

**Tech Stack:** Python 3.14、BeautifulSoup、pytest、既存I1/I2型とSQLite repository。

**Spec:** `docs/i2-site-parsing-design.md` と本作業の明示要件。I4・作品確定・原作探索判断は対象外。

## Global Constraints

- 原本HTML、実作品本文、DBはGitへ含めない。
- 実ページ解析は保存原本の隔離コピーで行い、関連カテゴリURLは1ページだけI1取得する。
- 投稿番号・名前・trip・日時・uid・本文を観測どおり保持し、推定補完しない。
- sidebar、コメント、広告を投稿境界に含めない。
- branch `codex/aaarchive-yaruobook-adapter`へ通常pushし、merge/main更新は行わない。

## Review Focus

- WordPressの`p`/`cat` queryとcanonical URLが記事・一覧の役割とidentityに反映される。
- 記事の`dt.author-res-dt`と対になる`dd.author-res`だけを投稿として扱い、コメントとsidebarを除外する。
- `br`、NBSP、タブ、全角空白を保ち、欠落bodyやレス番号を補正しない。
- 一覧カード外側の`entry-card-wrap` URLを順序どおり抽出し、sidebarのカードを除外する。
- 原作スレッドURLがページにない場合、候補を作らず未確認として残す。

---

### Task 1: adapterとregistryのfixture回帰

**Files:**
- Create: `src/aaarchive/parsing/adapters/yaruobook.py`
- Modify: `src/aaarchive/parsing/registry.py`
- Create: `tests/test_yaruobook_adapter.py`
- Modify: `tests/test_parsing_service.py`
- Modify: `README.md`

**Interfaces:** `SiteAdapter`を実装し、記事は`ArticleObservation`/`PostObservation`/`SourceLinkCandidate`、カテゴリ一覧は`AggregateIndexEntry`として返す。

- [x] 合成fixtureで記事のquery/canonical identity、掲載レスメタ、本文空白、欠落body、カテゴリ/前後話/原作リンク、コメント/sidebar除外を検証する。
- [x] 合成fixtureで`?cat=`一覧のカード順・URL・タイトル・日時とsidebar除外を検証する。
- [x] default registry経由のParseServiceとrepository readbackを検証する。
- [x] 失敗を確認してからadapterを実装し、関連回帰を通す。
- [x] READMEへ対応範囲、実ページ観測、制約を追記する。

### Task 2: 実保存原本・品質検査・branch公開

**Files:** 隔離workspaceのみ更新し、上記の製品コード、テスト、README、実装計画をstageする。

- [x] project IDとraw SHAを隔離コピーで確認し、記事原本とカテゴリ一覧をI2で解析する。実作品workspaceは変更しない。
- [x] Ruff lint/format、strict mypy、pytest `-n auto`、関連直列pytest、worktree/ stage-0サイズ検査、diff-checkを実行する。
- [x] 差分とstage対象を確認し、関連変更をcommitして通常pushする。
