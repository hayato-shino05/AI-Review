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

## 第 2 波: 運用ダッシュボードと公開後ポリシー（AtoZ ラウンド 2–7）

`docs/upgrade-notes.md` の第 1 波に続く変更です。いずれもコードに実装済みで、ファイル参照が正本です。

| 領域 | モジュール | 動作 |
|---|---|---|
| 運用ダッシュボード | `pr_agent/servers/dashboard.py` + `web/` | `/dashboard/` で vanilla JS SPA（PR 受信トレイ/詳細、⌘K/Ctrl-K コマンド パレット、VI/EN i18n、ハッシュ永続化フィルタ、vim ナビゲーション、severity ドーナツ、設定ビューア/エディタ）を、`/api/dashboard/` で JSON API（overview、queue、circuits、models、activity、eval、benchmarks、runs、analytics、settings、eval/run、eval/jobs）を提供。localhost 向けで、nginx は `/api/v1/` と `/retrigger` のみプロキシするため公開面には出ません。読み取りはファイル size/mtime キーのパース キャッシュ + 5 秒 TTL 描画キャッシュの 2 層で、エラーはキャッシュしません。 |
| ラン ストア + 失敗アラート | `pr_agent/algo/review_run_store.py` | 各コマンド実行を `repo_memory/review_runs.jsonl` に原子的追記（2000 行上限、超過時は最古半分をアトミック書き換え、ダッシュボード詳細用の bounded ファインディング ペイロード付き）。`repo_memory/failure_alerts.json` が repo+PR ごとの連続失敗カウンタを管理し、3 連続失敗で集約「レビューが失敗し続けています」通知を PR に投稿（6 時間スロットル、エントリは 30 日失効・500 件上限）。すべてフェイル オープン。 |
| ログ ローテーション | `pr_agent/log/__init__.py` | `pr-agent.log` が `AI_REVIEW_LOG_MAX_BYTES`（既定 50 MiB）超過で copytruncate ローテーション（`.1`〜`.3`、既定 3 世代、60 秒間隔）。アクティブ パス維持のためダッシュボード tail 読みと `scripts/log_panel.py`、SSE ストリームは継続動作。`AI_REVIEW_LOG_PATH`/`_MAX_BYTES`/`_BACKUPS`/`_ROTATION_INTERVAL` で調整。**移行メモ**: 外部 logrotate を同ファイルに使っていた場合は両方のローテーターを無効化しないでください — copytruncate 意味論上は安全ですが無駄です。内蔵ガードを残して logrotate スタンザを外すか、環境変数で調整/無効化してください。 |
| デルタ レビュー | `pr_agent/algo/pr_processing.py` + `pr_agent/servers/github_app.py` | `[github_app].delta_review_enabled`（既定オフ）で `synchronize` 再トリガー時に `repo_memory/delta_state.json` の最終レビュー済み head SHA 以降の差分ファイルのみにスコープ。状態欠落・比較エラー・空スコープはフル レビューへフェイル オープン。 |
| リポジトリ別レビュー指示 | `[pr_reviewer].repo_instructions_enabled` | PR ベース ref から `.shino-review.md`、`.github/shino-review.md`、`AGENTS.md`、`CLAUDE.md`（先勝ち、約 8 KB 上限）を取得し untrusted な REPO INSTRUCTIONS セクションとして注入。ファイル不在/取得失敗は無害。 |
| 修正済みスレッド解決 | `[pr_reviewer].resolve_fixed_review_threads` / `_max` | 完全レビュー 実行が前回ファインディングを RESOLVED と判定した際、PR-Agent 投稿のレビュースレッドを GraphQL `resolveReviewThread` で解決。バッチ・ベスト エフォート（失敗は警告のみ）、1 実行あたり既定 20 件上限。 |
| コミット ステータス | `[pr_reviewer].review_status_check_enabled` | レビュー後に PR head SHA へ GitHub コミット ステータス（context `ai-review/shino`）を投稿。成功時はファインディング サマリ、エラー時は failure。ベスト エフォート、GitHub のみ、既定オフ。 |
| アウトデート率 | `[pr_reviewer].outdated_rate_footer_enabled` | 公開レビュー末尾に解決済み割合メトリクスを追記（既定オフ）。`OUTDATED_RATE` 構造化ログ行はフラグに関係なく常時出力。 |
| オート アプルーブ | `[github_app].auto_approve_enabled` / `_max_severity` / `_repos` + `pr_agent/tools/pr_reviewer.py::_maybe_auto_approve` | 保守的ゲート: `publish_output` 有効、P0/P1 なし、残り全ファインディングが検証器 CONFIRMED かつ `auto_approve_max_severity`（既定 P3）以下、非ドラフト、`auto_approve_repos` 許可リスト（空 = 全リポジトリ）、リポジトリごと 1 時間 1 回（`repo_memory/auto_approve_state.json`）。失敗/タイムアウト/スキップ/増分/カバレッジ不完全は決して承認しない。既定オフ。 |
| fix_commit サジェスチョン | `[pr_reviewer].fix_commit_enabled` + `_preserve_commit_suggestion_fences`（`pr_reviewer.py`） | issue_content 内の整形式 ```` ```suggestion ```` ブロックを ```` ```text ```` へ降格せず保持し、GitHub ネイティブの「Commit suggestion」ボタンを有効化。モデル出力フェンスのみ対象で修正コードは捏造しない。GitHub のみ、既定オフ。 |
| 設定書き込み パス | `pr_agent/config_utils.py` + `pr_agent/config_loader.py::apply_dashboard_overrides` + `POST /api/dashboard/settings` | ホワイトリスト済み非シークレット キーを `repo_memory/dashboard_overrides.toml` に原子的（0600）書き込みし Dynaconf 最終優先レイヤーとして適用。シークレット形状キー名は API 境界とマージ時に拒否。新規リクエストへ即時反映、インポート時定数は再起動まで旧値。 |
| 評価ベースライン ゲート | `evals/runner.py`（`--check-baseline`/`--update-baseline`/`--corpus`）+ `evals/baseline.json` + `.github/workflows/eval.yml` | 実行メトリクスを baseline と比較し回帰時 exit 1。対象: `recall_rate`（許容 0.05）、`average_judge_score`（0.3）、`false_positives`（0）、`total_p1`（0）。夜間ワークフロー `eval.yml` が self-hosted `ai-review` ランナーで `--dry-run --check-baseline` を実行（cron `17 2 * * *`）し、回帰したパイプラインはスケジュール ワークフローを失敗させます。`workflow_dispatch` の `mode=no-llm` はゲートをスキップするパーサー検証のみです。ハード コーパスは `evals/corpus/review_cases_hard.json` の 24 ケース（`--corpus`、`gen_hard_cases.py` で再生成）。ジャッジ証拠キャップ `evals/judge.py::apply_evidence_cap` が、差分証拠を `reason` に引用しない overall ≥ 4.5 の PASS を 4.0 にキャップ。 |

### 第 2 波の環境変数 / 運用ノート

| 変数/ファイル | 既定値 | 用途 |
|---|---|---|
| `AI_REVIEW_LOG_PATH` | 候補パス自動解決 | ローテーション/ダッシュボードが監視するログ パス |
| `AI_REVIEW_LOG_MAX_BYTES` | `52428800` | ローテーション サイズ上限（`0` 以下で無効） |
| `AI_REVIEW_LOG_BACKUPS` | `3` | 保持するローテーション済みコピー数 |
| `AI_REVIEW_LOG_ROTATION_INTERVAL` | `60`（秒） | ローテーション チェック間隔 |
| `repo_memory/dashboard_overrides.toml` | なし | ダッシュボード設定書き込みの最終優先オーバーライド（シークレット キー拒否） |
| `repo_memory/review_runs.jsonl` / `failure_alerts.json` / `delta_state.json` / `auto_approve_state.json` | 自動生成 | ラン ストア、失敗アラート、デルタ ウォーターマーク、オート アプルーブ レート制限 |

運用上の注意:

- ダッシュボードは localhost 向けです。nginx は `/api/v1/` と `/retrigger` のみをプロキシするため、`/dashboard/` と `/api/dashboard/` は外部に公開されません（SSE ログ ストリーム `/api/v1/logs/stream` のみ `/api/v1/` 配下として到達可能）。公開が必要な場合は別途アクセス制御を設計してください。
- `auto_approve_enabled`、`fix_commit_enabled`、`review_status_check_enabled`、`outdated_rate_footer_enabled`、`delta_review_enabled` はすべて既定オフです。有効化は影響範囲を確認してから行ってください。オート アプルーブは P0/P1・ドラフト・未検証ファインディングを常にブロックします。
- 設定書き込みはホワイトリスト済みキーのみです。`.secrets.toml` のシークレット類はダッシュボードからは変更できず、引き続きファイル編集 + サービス再起動が必要です。
- `review_runs.jsonl` と `failure_alerts.json` はフェイル オープンです。ストア障害は警告ログのみでレビューを中断しません。ダッシュボード エンドポイントもフェイル ソフトで、読み取り不可/欠落した repo_memory ファイルは空ペイロードを返し 500 にはなりません。
- `review_runs.jsonl` は追記専用で、切り詰め時はアトミックな temp ファイル書き換えを行います。サービス実行中に tail/grep しても安全です。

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
