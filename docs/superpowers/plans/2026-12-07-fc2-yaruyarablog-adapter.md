# FC2 やるやらブログ adapter Implementation Plan

> **For agentic workers:** Use `superpowers:executing-plans` inline in the current checkout. Do not create a worktree or delegate. Steps use checkbox syntax.

**Goal:** 保存済みのやるやらブログ FC2 記事を既存I2の共通記事・投稿モデルへ解析する。

**Architecture:** `yaruyarablog.blog.fc2.com` の記事URLだけを認識する専用adapterを追加する。記事entry内の `.aa` テキストから番号付きheaderを境界として投稿を切り出し、関連記事とカテゴリリンクを投稿本文から分けて候補化する。既存FC2・Yaruobook・掲示板adapterは変更しない。

**Tech Stack:** Python 3.14、BeautifulSoup、既存I2モデルとparser、pytest。

**Spec:** `docs/i2-site-parsing-design.md`、TaskHub #318、および今回の明示要件。

## Global Constraints

- `src/**` と `scripts/**` のPythonコードは1ファイル65,536 bytes以下かつ1,500物理行以下とする。
- 原本HTML、AA作品本文、実作品DBをGitへ含めない。fixtureは実HTMLの構造を残す最小限の合成・縮約版とする。
- 保存済み実HTMLの受入解析ではDB・原本を読み取り専用とし、ネットワーク取得や本番parse保存を行わない。
- 追加worktree、subagent、main merge、push、本番DB更新、全話取得を行わない。

## Review Focus

- URLが対象FC2ホスト・記事番号形式に一致するときだけ記事adapterを選択する。
- スポンサーentry、コメント、ページナビ、関連記事を投稿境界として扱わない。
- `br`、全角空白、NBSP、AA行を含む投稿本文を保持し、番号・名前・trip・日時・IDをheaderから抽出する。
- 同作品記事とカテゴリリンクを候補化し、別作品・広告・コメントリンクを混ぜない。
- 実HTMLに原作スレッドURLがない場合はthread候補を作らず、未確認として報告する。

---

### Task 1: やるやらブログ記事adapter

**Files:**
- Create: `src/aaarchive/parsing/adapters/fc2_yaruyarablog.py`
- Create: `tests/fixtures/fc2_yaruyarablog_article.html`
- Create: `tests/test_fc2_yaruyarablog_adapter.py`
- Modify: `src/aaarchive/parsing/registry.py`
- Modify: `tests/test_parsing_service.py`
- Modify: `README.md`

**Interfaces:**
- Consumes: `AdapterContext`, `ParsePage`, `ArticleObservation`, `PostObservation`, `SourceLinkCandidate`。
- Produces: `FC2YaruyarablogAdapter` (`adapter_id="fc2_yaruyarablog"`, `revision="1"`)。記事の表示タイトル、投稿一覧、同作品リンク、カテゴリ候補をI2型で返す。記事URL以外は認識しない。

- [ ] `tests/test_fc2_yaruyarablog_adapter.py` に、最小fixtureのタイトル、記事ID、複数投稿の番号/名前/trip/日時/ID、AA本文の空白・改行、同作品リンクとカテゴリ候補、広告・コメント除外、別ホスト・一覧URLの非認識を検証するテストを書く。
- [ ] 対象テストを実行し、adapter未登録による失敗を確認する。
- [ ] 専用adapterを実装してdefault registryへ登録する。記事本文は `.aa` 内の `名前` と投稿日を含む行だけで分割し、本文中の空白を圧縮しない。
- [ ] 対象adapter、default-registry経由のParseService、既存FC2、Yaruobook、したらば・やる夫狐テストを実行する。
- [ ] `fetch_id=1` のraw bytesを読み取り専用で直接解析し、指定SHA、タイトル、119件の投稿、関連記事・カテゴリ候補、thread候補なしを確認する。
- [ ] READMEに認識範囲と実HTMLで確認した限界を短く記録し、`git diff --check` とサイズ検査後に変更対象をcommitする。
