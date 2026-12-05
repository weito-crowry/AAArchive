# 基本アーキテクチャ

状態: DRAFT / 設計初版

## 1. 設計判断

ローカルファーストのPythonライブラリを中核とし、CLIを最初の操作入口とする。SQLiteと原本ファイルで開始し、外部DB、サービス、ジョブ基盤を必須としない。サイト固有のHTML解析、原作探索、内容分類、作品編集を分離する。小説等の出力処理はコアに逆依存させない。

```mermaid
flowchart TD
  P[作品と情報源の指定] --> A[Acquisition]
  A --> S[原本ストア]
  S --> C[まとめ解析 Adapter]
  C --> D[Discovery]
  D --> A
  S --> B[掲示板解析 Adapter]
  C --> M[Matching]
  B --> M
  M --> D
  M --> I[作者識別]
  I --> K[作品所属・種別分類]
  K --> E[エピソード構成・訂正関連付け]
  E --> V[検証・修正]
  V --> X[Export]
  X --> O[小説・HTML・その他]
  M --> R[(SQLite)]
  E --> R
  V --> R
```

取得・探索・照合は反復できる。図の循環は無制限探索を意味せず、取得件数・探索範囲・新規候補の有無により終了する。

## 2. 責務境界

| 機能 | 責務 | 持たない責務 |
|---|---|---|
| project | 作品登録、入力情報源、設定、作業状態 | HTML解析 |
| acquisition | HTTP、キャッシュ、原本保存、取得記録、リンク抽出 | 投稿意味判定 |
| adapters | 掲示板/まとめの構造から共通モデルへ変換 | DB書込み、分類 |
| discovery | Agent向け原作候補の検索・絞込み・根拠管理 | 初期の自律探索計画、HTTP固有処理、本文編集 |
| matching | 掲載レスと原作レスの照合、証拠・候補・状態 | 意味的な作品所属の決定 |
| classification | I4-A deterministic snapshotとI4-B外部Agent向け意味分類task/resultの検証・永続化 | 原本書換え、LLM呼出し、episode編集 |
| curation | 話構成、採否・順序、補足/訂正関連、手動修正 | 小説の本文生成 |
| repository | SQLite永続化、照会、migration、原本参照 | サイト固有処理 |
| pipeline | 工程実行、入力指紋、進捗、再開、処理結果集計 | 独自汎用Workflow言語 |
| export | 検証済みの作品スナップショットと外部形式への変換 | 原作取得や再分類 |
| interfaces | CLI、I3/I4-A/I4-B/I5-AのMCP、構造化操作 | 中核ロジックの重複 |

## 3. パッケージ構成（提案）

```text
src/aaarchive/
  domain/
  acquisition/
  adapters/
    boards/
    aggregators/
  discovery/
  matching/
  classification/
  curation/
  repository/
  pipeline/
  export/
  cli.py
tests/
  unit/
  integration/
  e2e/
  fixtures/
scripts/
docs/
```

実際に必要なモジュールから追加する。空の階層を全て先行生成しない。domainはHTTP、SQLite、LLM SDK、GUIに依存しない。アダプターは入力と解析結果を返す純粋な境界を基本とする。application/pipelineが取得、解析、永続化、分類を接続する。依存方向を守るためだけの過度なDIフレームワークは導入しない。

## 4. アダプター境界

- BoardAdapter: URLの認識・正規化、board/thread key抽出、スレッド一覧解析、スレッドHTML解析、取得候補URL生成。
- AggregatorAdapter: 目次/記事認識、次ページ・目次内リンク抽出、記事タイトル・掲載順候補・原作リンク・掲載レス抽出。
- 共通解析結果は検出したレコード、元資料参照、解析規則version、警告を含む。不明項目はnull等で表現する。未対応形式を空の正常結果にしない。
- 検出ルールはホスト名・URL・HTML特徴で決める。初期実証ではしたらばと実際に取得できるまとめサイトの1系統を実装する。汎用抽出はリンク・投稿ヘッダの候補検出までを基本とし、専用規則なしに確定結果を保証しない。
- CSSセレクター/正規表現による宣言的なサイト規則は再利用可能な場合に採用する。初期段階で万能な抽出DSLを作らない。
- LLMによる新規サイト構造分析は規則作成・検証の補助に限る。取得HTMLから生成された任意コードを自動実行しない。

## 5. 原作探索の外部境界

初期の探索主体はChatGPT等の外部LLM Agentとする。AgentがWeb検索、作者・作品の調査、次に取得する一覧/スレッドの選択、曖昧な照合判断を行い、AAArchiveは取得・解析・候補検索・決定的照合・根拠保存を担当する。I3でMCPを先行導入する。自律探索エンジンや外部Web検索APIを初期の必須条件にしない。定型探索の内製化は実利用で手順を蓄積してから判断する。詳細は [I3探索支援・MCP設計](i3-agent-discovery-design.md)。検索結果は未検証候補であり、照合で検証する。サイト取得失敗と検索候補なしを区別する。

## 6. I4-Aと外部Agent分類の境界

I4-Aは指定されたI3 thread parse、article parse、match run、exact trip aliasから作者・掲載・根拠つき作品所属の決定的snapshotを作る。UID単独で作者を確定せず、作品所属・post kind・採否を意味判定しない。作者、掲載、work、kind、acceptanceの状態とorigin/reasonを独立してSQLiteへ保存し、同じ入力fingerprintを再利用する。

I4-BはI4-A immutable snapshotから、本文・ordinal順の前後文脈・機械的証拠を参照するfingerprint付き構造化taskを作る。外部Agentがwork belonging/post kindと理由・根拠参照を提出し、AAArchive core service/repositoryがschema、scope、fingerprintを検証してtaskごと一件のimmutable resultとして保存する。同条件のtask/resultは再利用する。原文は複製・更新せず、LLM API/Providerも呼び出さない。I4-Aの値とI4-B resultは別々に保持し、I5が使うresult集合は自動選択しない。詳細は[I4-B意味分類契約](i4b-semantic-classification-design.md)。

I5-Aは選択したI4-A run、semantic result集合、記事順根拠をfingerprint付きcuration snapshotに保存する。初期記事→episode/掲載occurrence seedと現在revisionを分け、SQLite migration v6を追加する。core service/repository/editor/projectionがbatch scope・revision・evidence・Unicode span・訂正競合・author overrideのstale状態を検証する。CLIとMCPはページング付き構造化操作を公開するがLLM/APIや記事内容の意味判定を行わない。本文は既存parse observationから必要時だけchunk取得し、原文・I4-A/Bは更新しない。契約は[I5-A設計](i5-curation-design.md)。

## 7. 実行方式

初期のパイプラインは単一プロセスで段階的に実行する。取得の待ち時間等は必要なら制限付き並列化するが、SQLite更新は一貫した書込み境界を持つ。再実行では対象単位の入力指紋・規則version・成果物参照を確認し、変更された工程と依存結果だけ再計算する。ユーザーの修正は保持する。例外時も取得済み原本と確定済み結果を残す。

CLIの想定操作（実装前に引数を確定）:
- project init/status
- source add
- discover
- acquire
- parse
- match
- classify
- curate
- review list/apply
- export
- run（対象範囲の連続処理、resume可能）

各コマンドは非対話実行と機械可読な結果を返せるようにする。runは同じサービスを呼び出す。初期は同期実行・中断再開を実現し、独自スケジューラやDBOS等は必要性を検証してから検討する。CodexBridge Workflowは将来この操作境界を利用できる。

## 8. 可観測性・終了

ログは工程、対象ID、件数、失敗理由を中心とし、原本全文・認証情報を標準出力へ無制限に流さない。取得、解析、照合、分類、構成を別々に計測する。未解決対象がある場合も確定結果を保存し、成果物にはcomplete/partialの状態と欠落を記載する。I3-Cやる夫BOOK実運用件数は[I3 closeout](i3-yaruobook-operational-closeout.md)、I4-A隔離snapshot集計は[I4-A実証記録](i4a-yaruobook-isolated-proof.md)に記録する。必須入力不正や永続化失敗はエラーとして扱う。詳細な終了コード、スキーマは実装契約で確定する。
