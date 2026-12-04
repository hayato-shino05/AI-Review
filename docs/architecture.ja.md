# アーキテクチャ

Shino AI Review のシステム構成要素とデータ フローを説明します。

## コンポーネント構成

- **Webhook サーバー** (`pr_agent/servers/github_app.py`): FastAPI ルータ。GitHub Webhook を `/api/v1/github_webhooks` で受信し、`/retrigger` でレビューの再トリガーを処理します。ディスパッチ前に `review_upgrade.apply_review_upgrade` を呼び出します。`uvloop` と `httptools` を非同期 ランタイムとして使用します。
- **運用ダッシュボード** (`pr_agent/servers/dashboard.py` + `web/`): `/dashboard/` で vanilla JS SPA を、`/api/dashboard/` で読み取り専用 JSON API を提供します（overview、queue、circuits、models、activity、eval、benchmarks、runs、analytics、settings、eval/run、eval/jobs）。localhost 向けで、nginx は `/api/v1/` と `/retrigger` のみをプロキシするため公開面には出ません（唯一の例外は `/api/v1/` 配下の SSE ログ ストリーム `/api/v1/logs/stream` で、`ops_panel.py` が提供しダッシュボードの Stream ビューが使用）。読み取りはファイル size/mtime キーのパース キャッシュと 5 秒 TTL の描画 JSON キャッシュの 2 層で、エラーはキャッシュしません。SPA は PR 受信トレイ/詳細、⌘K コマンド パレット、VI/EN i18n、ハッシュ永続化フィルタを備えます。
- **ラン ストアと失敗アラート** (`pr_agent/algo/review_run_store.py`): 各コマンド実行の完了/失敗を `repo_memory/review_runs.jsonl` に原子的追記（2000 行上限、超過時は最古半分をアトミック書き換え）。`repo_memory/failure_alerts.json` が repo+PR ごとの連続失敗カウンタを管理し、3 連続失敗で集約通知を PR に投稿（6 時間スロットル、30 日失効・500 件上限）。すべてフェイル オープンです。
- **ログ ローテーション** (`pr_agent/log/__init__.py`): `pr-agent.log` が `AI_REVIEW_LOG_MAX_BYTES`（既定 50 MiB）超過で、デーモン スレッドが copytruncate 方式で `.1`〜`.N`（既定 3 世代）へローテーション。アクティブ パスは維持され、ダッシュボード tail 読みと `scripts/log_panel.py` は継続動作します。
- **設定オーバーライド レイヤー** (`pr_agent/config_utils.py`、`pr_agent/config_loader.py::apply_dashboard_overrides`): `repo_memory/dashboard_overrides.toml` を Dynaconf マージ結果の最終優先レイヤーとして適用。`POST /api/dashboard/settings` がホワイトリスト済み非シークレット キーのみを書き込み、シークレット形状キー名は API 境界とマージ時に拒否。新規リクエストへ即時反映、インポート時定数は再起動まで旧値。
- **レビュー アップグレード** (`pr_agent/servers/review_upgrade.py`): `INSTRUCTIONS_VI/JA/EN`（4 段階トリアージ、重大度ラダー、証拠ラベル、誤検知禁止不変条件、エンジン描画 YAML 出力コントラクト）と `repo_memory/<repo>/feedback.jsonl` 由来の学習済み不変条件を注入します。`pr_agent/agent/pr_agent.py::_apply_review_upgrade_for_command` が CLI/直接呼び出し経路にも同じ適用を行い、Rust ゲートウェイは `pr-agent review` CLI 経由で恩恵を受けます。学習テキストは untrusted としてラベル付けされ、指示オーバーライド/ロール偽装を除去します。
- **レビュー エンジン** (`pr_agent/algo/` + `pr_agent/tools/pr_reviewer.py`): `rust_accel.py`、`model_routing.py`、`shino_context_enricher.py`、`git_patch_processing.py`、`review_merge.py` など。2 軸分離監査、4 段階トリアジ、信頼度スコアリング、XML 違反タグ生成を担います。
- **ファインディング検証器** (`pr_agent/algo/finding_verifier.py`): 公開前に `model_weak` の 2 パス目が各主要ファインディングを差分と照合（反証優先ルーブリック、per-finding 信頼度 0〜1、フェイル オープン、合計 180 秒デッドライン）。`pr_reviewer.py` が構造化出力公開前に配線します。
- **信頼度ゲーティング** (`pr_agent/tools/pr_reviewer.py`): `KeyIssuesComponentLink.confidence`（0.0-1.0）を検証器判定またはモデル自己申告から取得し、`[pr_reviewer].finding_confidence_threshold`（既定 0.4）未満を `[Informational]` 降格または削除（`finding_confidence_action`）。
- **ファジー重複排除** (`pr_agent/algo/fuzzy_dedup.py`、`inline_comment_dedup.py`): 同一ファイル ±40 行、トークン Jaccard ≥ 0.63、共有トークン ≥ 4。`key_issue`/`suggestion` フィンガープリント種別は相互抑制しません。
- **差分シークレット秘匿** (`pr_agent/algo/diff_redaction.py`): プロバイダ キー接頭辞、シークレット代入、Bearer トークン、接続文字列、PEM ブロックを `[REDACTED]` 化。行数保存でハンク整合を維持し、プロンプト組立の全ポイントに適用されます。
- **スキップ/回路/メモリ** (`pr_agent/algo/review_fingerprint.py`、`circuit_state.py`、`repo_memory.py`): PR 自身の差分フィンガープリントで自動実行のみスキップ（手動は常に実行）。モデルごとのサーキット ブレーカーを `$SHINO_CIRCUIT_STATE_FILE` に永続化。`repo_memory/` は `AI_REVIEW_REPO_MEMORY` で解決します。
- **静的トリアージ** (`pr_agent/algo/static_triage.py`): `SHINO_STATIC_TRIAGE`（既定 off）でゲートされる独立リンター トリアージ モジュール（15 リンター）。現時点ではパイプライン未統合です。
- **CI ゲート** (`pr_agent/cli.py`): `SHINO_REVIEW_CI_GATE=off|findings|strict` → 終了コード 0/2/8（既定 off）。
- **Rust ネイティブ コア** (`native_rust/src/lib.rs` → `libshino_native.so`): `shino_score_file`、`shino_estimate_tokens`、`shino_repair_yaml`、`shino_extract_defs` を C インターフェイスで公開。ctypes ラッパー経由で Python から呼び出し、ライブラリが利用できない場合は純粋 Python にフォールバックします。
- **モデル ゲートウェイ** (`model_routing.py` + `.secrets.toml`): 現行プライマリ `tokenrouter/deepseek/deepseek-v4.1-flash-1017-free`、フォールバックは OpenRouter `:free` チェーン（nemotron-3-ultra-550b → ernie-5.5-flash → super-vl → lightning → nano-omni → gemma-4-31b → gemma-4-26b）でフェイル ファスト フォールバック。`model_weak` は未設定で軽量パスは同一チェーンを使用。差分ハンク数とファイル数に基づく小規模 PR ルーティングも行います。
- **Git プロバイダ** (`pr_agent/git_providers/`): GitHub App、GitLab、Bitbucket、Azure DevOps などの Git ホスティング サービスとの連携。RS256 トークン認証と Webhook 署名検証を行います。
- **ヘルス モニター** (`monitor.py`): Herdr TUI ダッシュボード。サービス状態、ポート正常性、アクティブ モデル、最近のレビュー アクティビティを表示します。

## データ フロー

1. GitHub が Webhook イベントを `/api/v1/github_webhooks` に送信します。レビュー経路は 2 系統: FastAPI サーバー（`github_app.py`）は `PRAgent` をインプロセスで呼び、Rust ゲートウェイ（`rust_gateway/`）は `pr-agent --pr_url=... review` CLI を子プロセスとして起動します。
2. Webhook サーバーが署名を検証し、`apply_review_upgrade` でエリート指示と言語別ブロックを注入した上で、バックグラウンド タスクとしてレビュー処理を開始します。
3. レビュー エンジンが差分を取得し、プロンプト組立の各ポイントで `diff_redaction` がシークレットを `[REDACTED]` 化します。差分フィンガープリントが前回完了レビューと一致する自動実行はここでスキップされます（手動実行は常に続行）。
4. 2 軸分離監査（基準 軸と仕様適合 軸）を実行します。大規模 PR はリスク優先順位でチャンク分割され、逐次ループが `<already_found_findings>` ローリング サマリを各チャンクへ供給します。
5. Rust ネイティブ コアがリスク優先順位スコアリングを行い、3 層懐疑フィルタとファジー重複排除が検出結果を精査します。
6. モデル ゲートウェイ（9Router、ポート 20128）がプルリクエスト規模に応じたモデル チェーンで AI レビューを生成します。現行プライマリは `tokenrouter/deepseek/deepseek-v4.1-flash-1017-free` で、OpenRouter `:free` チェーンがフォールバックです（`provider.data_collection: deny` が既定）。
7. `finding_verifier` が `model_weak` による 2 パス目で各主要ファインディングを差分と照合し、REFUTED を除外。`finding_confidence_threshold` 未満は `[Informational]` 降格または削除されます。
8. 結果を 4 段階トリアジと信頼度スコア、Camo SVG バッジ、構造化 XML 違反タグと共に GitHub プルリクエスト レビューとして公開します。公開後の副作用として、RESOLVED 判定された前回ファインディングのレビュースレッド解決（`resolve_fixed_review_threads`、GraphQL `resolveReviewThread` バッチ）、コミット ステータス投稿（`review_status_check_enabled`、context `ai-review/shino`）、アウトデート率フッター/ログ（`outdated_rate_footer_enabled`）、保守的オート アプルーブ（`auto_approve_enabled`、全ゲート通過時のみ）がベスト エフォートで実行されます。
9. 実行完了/失敗は `review_run_store` が `repo_memory/review_runs.jsonl` に記録し、連続失敗は `failure_alerts.json` でスロットル管理されます。ダッシュボードの `/api/dashboard/*` がこれらのファイルと `pr-agent.log` を読み取り専用で集約して表示します。
10. CLI 実行時は `SHINO_REVIEW_CI_GATE` がレビュー結果を終了コード 0/2/8 にマッピングできます。`/retrigger` エンドポイントまたは `@shino-review review` コメントでレビューを再トリガーできます。`delta_review_enabled` 有効時は `synchronize` トリガーで `repo_memory/delta_state.json` の最終レビュー済み head SHA 以降の差分ファイルのみにスコープします（フェイル オープン）。
