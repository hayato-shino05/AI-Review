# アップグレード ノート — レビュー パイプライン強化ウェーブ

運用者向けのレビューパイプライン アップグレード概要です。以下の各項目はコードに実装済みで、ファイル参照が正本です。

## モデル チェーン

- プライマリ: `openai/openrouter/nvidia/nemotron-3-ultra-550b-a55b:free`
- フォールバック（`.secrets.toml [config].fallback_models`）:
  `ernie-5.5-flash-preview:free` → `nemotron-3.5-super-vl:free` →
  `nemotron-3.5-lightning:free` → `nemotron-3-nano-omni-30b-a3b-reasoning:free` →
  `gemma-4-31b-it:free` → `gemma-4-26b-a4b-it:free`（すべて OpenRouter
  ゲートウェイ `[openai].api_base` 経由）。
- `model_weak` = `nemotron-3-nano-omni-30b-a3b-reasoning:free` — ファインディング検証器などの軽量パスで使用。
- `ai_timeout = 180`、`retry_same_model_on_timeout = false`。

## 変更内容

| 領域 | モジュール | 動作 |
|---|---|---|
| 全エントリ ポイントのエリート指示 | `pr_agent/servers/review_upgrade.py`、フック `pr_agent/agent/pr_agent.py::_apply_review_upgrade_for_command` | `INSTRUCTIONS_VI/JA/EN`（4 段階トリアージ、重大度ラダー、証拠ラベル、誤検知禁止不変条件、エンジン描画 YAML コントラクト）を Webhook、`/retrigger`、CLI、Rust ゲートウェイ（`pr-agent review` CLI を起動）で適用。`repo_memory/<repo>/feedback.jsonl` 由来の学習済み不変条件はサニタイズして注入（untrusted ラベル、指示オーバーライド/ロール偽装の除去、長さ制限）。 |
| ファインディング検証器 | `pr_agent/algo/finding_verifier.py`、`pr_agent/tools/pr_reviewer.py` で構造化公開前に配線 | `model_weak` の 2 パス目: 反証優先ルーブリック、CONFIRMED/REFUTED/INSUFFICIENT_EVIDENCE 判定、per-finding 信頼度 0〜1、フェイル オープン、合計 180 秒デッドライン（`finding_verification_*` キー）。 |
| 信頼度ゲーティング | `KeyIssuesComponentLink.confidence`（`pr_agent/algo/output_models.py`）、`_apply_finding_confidence_gating`（`pr_reviewer.py`） | `[pr_reviewer].finding_confidence_threshold`（0.4）+ `finding_confidence_action`（`demote`/`drop`）。信頼度欠落は常にファインディングを保持。 |
| ファジー重複排除 | `pr_agent/algo/fuzzy_dedup.py`、`inline_comment_dedup.py` | 同一ファイル ±40 行、トークン Jaccard ≥ 0.63、共有トークン ≥ 4。`key_issue`/`suggestion` フィンガープリント種別は相互抑制しない。抑制はログ記録。 |
| 差分シークレット秘匿 | `pr_agent/algo/diff_redaction.py`、`pr_agent/algo/pr_processing.py` の 4 プロンプト ポイント + `pr_line_questions.py` に適用 | プロバイダ キー接頭辞、引用/非引用シークレット代入、Bearer トークン、資格情報付き接続文字列、PEM ブロック → `[REDACTED]`。行数保存。`[config].enable_diff_secret_redaction = false` で無効化可能。 |
| 変更なしスキップ | `pr_agent/algo/review_fingerprint.py` + `pr_reviewer.py` | PR 自身の差分コンテンツ フィンガープリント（ハンク ヘッダー/コンテキスト除外）。自動実行のみスキップ、手動実行は常に実行（`[pr_reviewer].enable_review_skip`）。 |
| サーキット ブレーカー永続化 | `pr_agent/algo/circuit_state.py` | モデルごとのブレーカー状態がプロセス再起動をまたいで存続。`$SHINO_CIRCUIT_STATE_FILE`（既定 `<repo_memory>/.circuit_state.json`）。`SHINO_CIRCUIT_PERSIST=0` で無効化。 |
| リポジトリ メモリ | `pr_agent/algo/repo_memory.py` | ルート解決: `AI_REVIEW_REPO_MEMORY` → リポジトリ相対 `repo_memory/` → レガシー パス。 |
| チャンク レビュー | `pr_agent/tools/pr_reviewer.py` + `pr_agent/algo/chunk_context.py` | 逐次チャンク ループが各チャンクへ `<already_found_findings>` ローリング サマリ（untrusted ラベル付き）を供給。`semantic_chunking`（既定オフ）でインポート連結ファイルを連続配置。Shino コンテキスト（パス ルール、リンク Issue、抑制）もチャンク パスに適用。 |
| 静的トリアージ | `pr_agent/algo/static_triage.py` | 独立リンター トリアージ（15 リンター）、`SHINO_STATIC_TRIAGE`（既定 off）でゲート。**パイプラインへの統合はまだです。** |
| CI ゲート | `pr_agent/cli.py` | `SHINO_REVIEW_CI_GATE=off|findings|strict` → `review`/`review_pr` で終了コード 0/2/8。`SHINO_REVIEW_SCORE_FLOOR`（既定 50）がハード フェイル閾値。既定 off。 |
| プライバシー / リトライ | `pr_agent/algo/ai_handlers/litellm_ai_handler.py` | OpenRouter `provider.data_collection: deny` が既定（`SHINO_OPENROUTER_DATA_COLLECTION=allow|deny`）。呼び出しごとのクライアント リトライは `SHINO_LLM_NUM_RETRIES` → `[config].num_retries` → 1。 |

## 環境変数（新規/運用）

| 変数 | 既定値 | 用途 |
|---|---|---|
| `SHINO_REVIEW_CI_GATE` | `off` | `off`/`findings`/`strict` → 終了コード 0/2/8 |
| `SHINO_REVIEW_SCORE_FLOOR` | `50` | CI ハード フェイルのスコア下限 |
| `SHINO_OPENROUTER_DATA_COLLECTION` | `deny` | OpenRouter データ収集ポリシー |
| `SHINO_LLM_NUM_RETRIES` | config/`1` | LiteLLM 呼び出しごとのクライアント リトライ |
| `SHINO_STATIC_TRIAGE`（+ `_TOOLS`、`_TIMEOUT`、`_BUDGET`、`_MAX_FILES`、`_MAX_FINDINGS`、`_PROMPT_CHARS`、`_LINE_TOLERANCE`、`_OVERLAP`） | `off` | オプトイン リンター トリアージ（未配線） |
| `AI_REVIEW_REPO_MEMORY` | リポジトリ `repo_memory/` | 学習済み不変条件 + サーキット状態のルート |
| `SHINO_CIRCUIT_STATE_FILE` | `<repo_memory>/.circuit_state.json` | サーキット ブレーカー状態ファイル |
| `SHINO_CIRCUIT_PERSIST` | 有効 | `0` で永続化を無効化 |

## ベンチマーク / 評価エビデンス

- ジャッジ付きパイプライン評価: `evals/runs/2026-11-30-174624/` —
  `ai-review-pipeline` スイート 6/6 合格、accuracy 1.0（precision/recall/F1 1.0）、
  ジャッジ モデル `openrouter/nvidia/nemotron-3.5-lightning:free`（`evals/harness_eval.js` 経由）。
  `evals/runs/2026-11-30-170742/` も同結果。
- 日次実パイプライン評価: `evals/history/eval-20261130-154045.json` —
  recall_rate 1.0、誤検出 0、平均ジャッジ スコア 5.0（4 ケース）。
- `evals/specs/` の構造的不変条件スイートがアップグレード モジュール
  （モデル チェーン、レビューフック、検証器、ファジー重複排除、差分秘匿、配線）を固定。
  `evals/harness_eval.js` が参照する外部 eval エンジン経由で実行。
- 運用者が報告したアップグレード ウェーブのベンチマーク値: モデル チェーン
  2/6 → 7/7 稼働、仕込みバグ再現率 8/8、ガード ケースでの検証器誤検出 1 → 0。
  これらは手動ベンチマーク実行の記録であり、上記の eval 成果物が再現可能な記録です。

## 運用上の注意

- 検証器と信頼度ゲートはすべての経路でフェイル オープン: 検証器エラーや信頼度欠落でレビューが失われることはありません。
- 秘匿の唯一のオプトアウトは `[config].enable_diff_secret_redaction = false` です。無効化は推奨しません。
- 変更なしスキップは自動トリガーのみに影響します。新規パスを強制するには `@shino-review review` コメントまたは `/retrigger` を使用してください。
- `SHINO_STATIC_TRIAGE` は現時点で公開出力に影響しません — モジュールは `pr_reviewer.py` への配線まで独立しています。
