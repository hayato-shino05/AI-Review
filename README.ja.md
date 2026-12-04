# Shino AI Review（PR-Agent カスタム エンジン）

Qodo PR-Agent をカスタマイズした自動 AI コード レビューです。`ja`、`vi`、`en` の 3 か国語レビュー、GitHub App と RS256 トークン認証、Greptile PR 本文レビュー ブロックと Cubic XML 違反レビュー要約によるベンチマーク形式の出力に加え、強化されたレビューパイプライン（全エントリ ポイントへのエリート レビュー指示、2 パス ファインディング検証器、信頼度ゲーティング、ファジー重複排除、プロンプト用シークレット秘匿、変更なしスキップ、CI 重大度ゲート）と、localhost 向け運用ダッシュボード（`/dashboard/`）、構造化ラン ストア、ログ ローテーション、保守的オート アプルーブ ゲートをサポートします。

## INDEX

- [概要](#概要)
- [アーキテクチャ](#アーキテクチャ)
- [主な機能](#主な機能)
- [ディレクトリ構造](#ディレクトリ構造)
- [インストールと実行](#インストールと実行)
- [systemd サービス](#systemd-サービス)
- [ヘルス モニター](#ヘルス-モニター)
- [運用ダッシュボード](#運用ダッシュボードdashboard)
- [レビューの再トリガー](#レビューの再トリガー)
- [設定（.secrets.toml）](#設定-secretstoml)
- [repo_memory ファイル](#repo_memory-ファイル)
- [環境変数](#環境変数)
- [評価（evals/）](#評価evals)

## 概要

Shino AI Review は、FastAPI と `uvloop`/`httptools` で構築した GitHub App Webhook サーバーです。Rust ネイティブ コア（`libshino_native.so`）、モデル ゲートウェイ（9Router、ポート 20128）をバックエンドに持ちます。プルリクエストを「基準」と「仕様適合」の 2 軸で分離監査し、3 層懐疑フィルタ、パスベース ルール検出、リンクされた Issue コンテキスト、校正済み信頼度スコア、大規模 PR のリスク優先順位チャンク処理、生成→検証レビュー ループを用いてレビューします。レビュー結果は、持続的な GitHub プルリクエスト レビューとしてインライン コメントとインタラクティブな再トリガー バッジと共に公開されます。

運用面では、localhost のみで公開される SPA ダッシュボード（`/dashboard/`、JSON API は `/api/dashboard/`）が PR 受信トレイ、実行履歴、モデル チェーン、サーキット ブレーカー、評価ジョブ、設定ビューアを提供します。実行ごとの構造化レコードは `repo_memory/review_runs.jsonl` に追記され、連続失敗は `repo_memory/failure_alerts.json` でスロットル管理されます。

## アーキテクチャ

- **FastAPI + uvloop/httptools**: 非同期 Webhook サーバー。GitHub Webhook を `/api/v1/github_webhooks` で受け、`/retrigger` でレビューの再トリガーを処理します。ポート 3000 で gunicorn が動作し、nginx がポート 80 でプロキシします。nginx は `/api/v1/` と `/retrigger` のみをプロキシするため、`/dashboard/` と `/api/dashboard/` は公開 Webhook 面には出ません。
- **運用ダッシュボード**（`web/` + `pr_agent/servers/dashboard.py`）: 依存関係なしの JS SPA を `/dashboard` で、読み取り主体の JSON API を `/api/dashboard/*` で提供します。nginx は `/dashboard` と `/api/dashboard` をプロキシしないため、コンソールはホスト上（localhost/SSH トンネル）でのみ到達可能です。例外は SSE ログ ストリーム `/api/v1/logs/stream` で、`/api/v1/` 配下のためプロキシされ、ダッシュボードの Stream ビューが使用します。読み取りはファイルの size/mtime をキーにしたパース キャッシュ + TTL キャッシュで、ファイル由来データは 1 回の stat 呼び出しより古くなりません。エラーはキャッシュしません。
- **Rust ネイティブ コア**（`native_rust/` → `libshino_native.so` 経由で `rust_accel.py`）: ctypes ラッパーで純粋 Python フォールバックを備えます。`shino_score_file`（リスク優先順位スコアリング）、`shino_estimate_tokens`、`shino_repair_yaml`（ネイティブ YAML 自動修復）、`shino_extract_defs`（シンボル/定義抽出）を公開します。
- **モデル ゲートウェイ**（`.secrets.toml` モデル チェーン + `model_routing.py`）: 現行デプロイのプライマリは `openai/tokenrouter/deepseek/deepseek-v4.1-flash-1017-free` で、OpenRouter `:free` チェーン（nemotron-3-ultra-550b-a55b → ernie-5.5-flash-preview → nemotron-3.5-super-vl → nemotron-3.5-lightning → nemotron-3-nano-omni-30b-a3b-reasoning → gemma-4-31b-it → gemma-4-26b-a4b-it）がフォールバックです。`model_weak` は未設定で、軽量パスはプライマリ→フォールバック チェーンを使用します。`retry_same_model_on_timeout = false`。`model_routing.py` は差分ハンク/ファイル数の制限に基づき、小規模 PR を安価なプライマリ モデルにルーティングします。
- **エリート レビュー アップグレード**（`pr_agent/servers/review_upgrade.py`）: `INSTRUCTIONS_VI/JA/EN` ブロック — 4 段階トリアージ、重大度ラダー、証拠ラベル、誤検知禁止不変条件、エンジン描画 YAML 出力コントラクト — をすべてのレビュー エントリ ポイント（Webhook、`/retrigger`、CLI、Rust ゲートウェイ）で `pr_agent/agent/pr_agent.py::_apply_review_upgrade_for_command` 経由で適用します。`repo_memory/<repo>/feedback.jsonl` 由来の学習済み不変条件はサニタイズして注入します（untrusted ラベル、指示オーバーライド/ロール偽装の除去）。
- **ファインディング検証器 + 信頼度ゲーティング**（`pr_agent/algo/finding_verifier.py`、`pr_agent/tools/pr_reviewer.py`）: 2 回目の安価モデル パスが各主要ファインディングを差分と照合し、反証優先ルーブリックで 0〜1 の信頼度を付与、REFUTED を公開前に除外。エラー時はフェイル オープン（合計 180 秒デッドライン）。`finding_confidence_threshold`（既定 0.4）未満のファインディングは `finding_confidence_action` に従い `[Informational]` に降格または削除されます。
- **ファジー重複排除**（`pr_agent/algo/fuzzy_dedup.py`、`inline_comment_dedup.py`）: トークン Jaccard ≥ 0.63、同一ファイル ±40 行以内、共有トークン ≥ 4。`key_issue` と `suggestion` のフィンガープリント種別は相互に抑制しません。すべての抑制はログに記録されます。
- **差分シークレット秘匿**（`pr_agent/algo/diff_redaction.py`）: プロバイダ キー接頭辞、引用/非引用のシークレット代入、Bearer トークン、資格情報付き接続文字列、PEM 秘密鍵ブロックを LLM 到達前に `[REDACTED]` へ置換。行数保存のためハンク ヘッダーと行番号が有効なままです。すべてのプロンプト組立ポイントと `pr_line_questions` に適用されます。
- **変更なしスキップ + サーキット ブレーカー + リポジトリ メモリ**（`pr_agent/algo/review_fingerprint.py`、`circuit_state.py`、`repo_memory.py`）: PR 自身の差分コンテンツ フィンガープリント（ハンク ヘッダーとコンテキスト行を除外）が一致する場合、自動トリガーのレビューをスキップ。手動実行は決してスキップしません。モデルごとのサーキット ブレーカーは `$SHINO_CIRCUIT_STATE_FILE`（既定 `<repo_memory>/.circuit_state.json`）でプロセス間永続化。リポジトリ メモリの場所は `AI_REVIEW_REPO_MEMORY` で解決します。
- **ラン ストア + 失敗アラート**（`pr_agent/algo/review_run_store.py`）: 完了/失敗した各コマンド実行を `repo_memory/review_runs.jsonl` に原子的に追記します（2000 行上限、超過時は最古の半分を破棄。ダッシュボード詳細ビュー用の bounded なファインディング ペイロード付き）。repo+PR ごとの連続レビュー失敗は `repo_memory/failure_alerts.json` でカウントし、3 連続失敗で集約「レビューが失敗し続けています」通知を PR に投稿（repo+PR ごとに 6 時間に 1 回へスロットル、エントリは 30 日で失効・500 件上限）。すべてフェイル オープンです。
- **ログ ローテーション**（`pr_agent/log/__init__.py`）: `pr-agent.log` が `AI_REVIEW_LOG_MAX_BYTES`（既定 50 MiB）を超えると、デーモン スレッドが copytruncate 方式で `pr-agent.log.1`〜`.N`（既定 3 世代）へローテーションします。アクティブ ファイルのパスは維持されるため、ダッシュボードの tail 読みと `scripts/log_panel.py` はそのまま動作します。間隔は `AI_REVIEW_LOG_ROTATION_INTERVAL`（既定 60 秒）。
- **設定オーバーライド レイヤー**（`pr_agent/config_utils.py` + `pr_agent/config_loader.py`）: `repo_memory/dashboard_overrides.toml` が Dynaconf マージ結果の最終優先レイヤーとして適用されます。ダッシュボードの `POST /api/dashboard/settings` がホワイトリスト済みの非シークレット キーのみを書き込み、シークレット形状のキー名は API 境界とマージ時の両方で拒否されます（多層防御）。新規リクエストには即時反映され、インポート時に捕捉されたモジュール定数は再起動まで旧値を保持します。
- **コンテキスト エンリッチメント**（`shino_context_enricher.py`）: パスベース ルール検出（`.shino/rules.yaml`、`.coderabbit.yaml`、`.greptile/rules.md`）、リンクされた Issue コンテキスト（`Closes #N` → 受容基準）、開発者フィードバック学習（誤検出 / 意図的抑制）、校正済み信頼度スコア（1/5 から 5/5 まで）、実際の差分サマリ。単発・チャンク両方のレビュー パスで実行されます。
- **チャンク レビュー**: 逐次チャンク ループに `<already_found_findings>` ローリング サマリ（untrusted ラベル付き）を持ち、後続チャンクが先行ファインディングを繰り返さないようにします。`semantic_chunking`（既定オフ）でインポート連結ファイルを連続配置。Rust ネイティブ `shino_score_file` がリスク順にソートします。
- **静的トリアージ（オプトイン、未配線）**（`pr_agent/algo/static_triage.py`）: `SHINO_STATIC_TRIAGE`（既定オフ）でゲートされる独立リント トリアージ モジュール。15 のリンター統合（ruff、bandit、flake8、pylint、mypy、eslint、tsc、semgrep、phpcs、phpstan、shellcheck、rubocop、golangci-lint、clang-tidy、clang-format）。レビューパイプラインへの統合はまだです。
- **CI 重大度ゲート**（`pr_agent/cli.py`）: `SHINO_REVIEW_CI_GATE=off|findings|strict` がレビュー出力を終了コード 0（合格）/2（実行可能ファインディング）/8（ハード フェイル / ブロッキング重大度）にマッピングします。既定オフ。
- **3 層懐疑フィルタ**: 差分ライン接地 / ハルシネーション フィルタ、重複排除、Chill/Balanced/Assertive プロファイル ノイズ フィルタ、開発者抑制。
- **Herdr TUI モニター**（`monitor.py`）: サービス状態、ポート正常性（3000/80/20128）、アクティブ モデル、タイムアウト、言語、`pr-agent.log` からの最近のレビュー アクティビティを表示するライブ ターミナル ダッシュボード。

## 主な機能

- **2 軸分離監査**: 軸 1 で基準/クリーン コード（12 の Fowler コード臭、5 問テスト ゲート）を確認。軸 2 で仕様適合（受容基準、未処理要件、スコープ クリープ）を確認します。
- **全経路エリート レビュー指示**: 重大度ラダー（[BLOCKING]/[IMPORTANT]/[NIT]/[QUESTION]）、4 段階トリアージ（[Actionable]/[Informational]/[Already-Addressed]/[False-Positive]）、証拠ラベル（[measured]/[inferred]/[guess]）、エンジン描画 YAML 出力コントラクト — Webhook、`/retrigger`、CLI、Rust ゲートウェイで `vi`、`ja`、`en` に注入されます。
- **生成→検証ループ**: 2 回目の安価モデル パスが各ファインディングを差分と照合（反証優先）、校正済み信頼度 0〜1 を付与し、反証済みを公開前に除外。閾値未満は降格または削除されます。
- **構造化 XML 違反タグ**: AI コーディング サブエージェントへの修復引き継ぎ用、機械解釈可能な `<review_findings>` ブロック。
- **レビュー ループ ガバナンス**: 最大 3 ラウンドのハード ストップ、ラウンド 2 以降はスコープ化されたコミット レビュー、GitHub GraphQL エイリアスによるレビュー スレッドの一括解決。
- **大規模 PR のリスク優先順位チャンク処理**: Rust ネイティブ `shino_score_file` でファイルをリスク順にソート。チャンク実行は先行ファインディングのローリング サマリを保持します。
- **変更なしレビュー スキップ**: PR 自身の差分フィンガープリントが不変の場合、自動トリガーは LLM パスをスキップ。手動実行は常にレビューします。
- **プロンプト シークレット秘匿**: 資格情報形状のコンテンツはモデル プロバイダ到達前に `[REDACTED]` へ置換されます。
- **インタラクティブな再トリガー バッジ**: ダーク/ライト モード対応の SVG 再トリガー バッジ。`/retrigger` Webhook エンドポイントにリンクします。
- **CI 重大度ゲート**: `SHINO_REVIEW_CI_GATE` が `pr-agent review` を終了コード 0/2/8 の CI チェックに変換します。
- **3 か国語レビュー**: `vi`、`ja`、`en` のみ。
- **GitHub App 認証**: `private-key.pem` による RS256 トークン認証。
- **運用ダッシュボード**: `/dashboard/` の SPA（PR 受信トレイ/詳細、⌘K パレット、i18n、設定ビューア）と `/api/dashboard/` の JSON API。
- **構造化ラン ストアと失敗アラート**: `repo_memory/review_runs.jsonl` の実行レコードと `repo_memory/failure_alerts.json` の連続失敗スロットル。
- **ログ ローテーション**: `pr-agent.log` の copytruncate ローテーション（既定 50 MiB × 3 世代、環境変数で調整可能）。
- **デルタ レビュー**: `github_app.delta_review_enabled` で、`synchronize` 再トリガー時に `repo_memory/delta_state.json` の最終レビュー済み head SHA からの差分ファイルのみにレビューを限定します。フェイル オープンで、状態欠落・比較エラー・空スコープは常にフル レビューに戻ります（既定オフ）。
- **リポジトリ別レビュー指示**: `pr_reviewer.repo_instructions_enabled` で、PR ベース ref から `.shino-review.md`、`.github/shino-review.md`、`AGENTS.md`、`CLAUDE.md`（先勝ち、約 8 KB 上限）を取得し、untrusted な REPO INSTRUCTIONS セクションとして注入します。ファイル不在や取得失敗は無害です。
- **修正済みスレッド解決**: `pr_reviewer.resolve_fixed_review_threads`（既定有効）で、完全レビュー 実行が前回ファインディングを RESOLVED と判定した際、対応する GitHub レビュースレッドを GraphQL `resolveReviewThread` で解決します。バッチ化・ベスト エフォートで、PR-Agent 自身が投稿したスレッドのみ対象、1 実行あたり `resolve_fixed_review_threads_max`（既定 20）で上限。`pr_reviewer.ask_line` の `resolve_threads` は `/ask_line` 経由の別経路です。
- **コミット ステータス**: `pr_reviewer.review_status_check_enabled`（既定オフ、GitHub のみ）で、レビュー実行後に PR head SHA へ GitHub コミット ステータス（context `ai-review/shino`）を投稿します。成功時はファインディング サマリ、エラー時は failure。ベスト エフォートで、ステータス書き込み失敗はレビューに影響しません。
- **アウトデート率**: `pr_reviewer.outdated_rate_footer_enabled`（既定オフ）で公開レビュー末尾に解決済み割合メトリクスを追記します。`OUTDATED_RATE` ログ行はこのフラグに関係なく常に出力されます。
- **オート アプルーブ**: `github_app.auto_approve_enabled`（既定オフ）の保守的ゲート付きポリシー。`publish_output` 有効、P0/P1 ファインディングなし、残りの全ファインディングが検証器 CONFIRMED かつ `auto_approve_max_severity`（既定 P3）以下、ドラフト PR でない、`auto_approve_repos` 許可リスト（空 = 全リポジトリ）、リポジトリごと 1 時間 1 回のレート制限（`repo_memory/auto_approve_state.json` に永続化）をすべて満たす場合のみ承認します。失敗・タイムアウト・スキップ・増分・ファイル カバレッジ不完全のレビューは決して承認しません。
- **fix_commit サジェスチョン フェンス**: `pr_reviewer.fix_commit_enabled`（既定オフ、GitHub のみ）で、ファインディングの issue_content に整形式の ```` ```suggestion ```` ブロックが含まれる場合、インライン レビュー コメント内でフェンスを ```` ```text ```` へ降格せず保持し、GitHub ネイティブの「Commit suggestion」ボタンを有効化します。モデルが出力したフェンスのみが対象で、修正コードを捏造することはありません。
- **設定書き込み パス**: ダッシュボードの設定タブからホワイトリスト済みキー（モデル、GitHub、OpenAI api_base、レビュー、スキル セクション）を `repo_memory/dashboard_overrides.toml` に永続化。シークレット形状キーは拒否され、書き込みは新規リクエストに即時反映されます。
- **評価ベースライン ゲート**: `evals/runner.py --check-baseline` が実行メトリクスを `evals/baseline.json` の許容誤差と比較し、回帰時に exit 1。ハード コーパスは 24 ケース（`evals/corpus/review_cases_hard.json`、JS/Go/TS/Python のバグ クラス + クリーン トラップ）。ジャッジには証拠キャップ（`evals/judge.py::apply_evidence_cap`）があり、差分の具体的証拠を `reason` に引用しない overall ≥ 4.5 の PASS は 4.0 にキャップされます。

## ディレクトリ構造

```
/opt/AI-Review/
├── pr_agent/
│   ├── algo/              # shino レビュー エンジン: rust_accel、model_routing、shino_context_enricher、git_patch_processing、
│   │                      #   review_merge、finding_verifier、fuzzy_dedup、diff_redaction、review_fingerprint、
│   │                      #   circuit_state、repo_memory、review_run_store、static_triage、chunk_context、pr_processing など
│   ├── servers/           # Webhook/運用サーバー: github_app.py（FastAPI + /retrigger）、dashboard.py（運用 SPA +
│   │                      #   JSON API）、ops_panel.py（レガシー パネル + SSE ログ ストリーム）、review_upgrade.py（エリート
│   │                      #   指示 + 学習済み不変条件）、gunicorn_config.py など
│   ├── agent/             # PRAgent オーケストレーション + CLI レビュー アップグレード フック
│   ├── config_utils.py    # dashboard_overrides.toml の読み書き/マージ（シークレット キー拒否）
│   ├── config_loader.py   # Dynaconf ローダー + apply_dashboard_overrides 最終レイヤー
│   ├── git_providers/     # GitHub/GitLab/Bitbucket/Azure DevOps プロバイダ
│   └── ...
├── native_rust/           # Rust ネイティブ コア（Cargo.toml、src/lib.rs、target/release/libshino_native.so）
├── rust_gateway/          # Rust Webhook/再トリガー ゲートウェイ（`pr-agent review` CLI を起動）
├── web/                   # 運用ダッシュボード SPA（index.html、app.js、app.css）
├── skills/                # shino-review、architecture-standards、security-hardening スキル
├── evals/                 # 評価ハーネス: runner.py、case_runner.py、judge.py、harness_eval.js、baseline.json、
│                          #   corpus/（review_cases.json + review_cases_hard.json）、specs/、cases/
├── repo_memory/           # 実行時状態: リポジトリ別 feedback.jsonl/学習済み不変条件、review_runs.jsonl、
│                          #   failure_alerts.json、delta_state.json、auto_approve_state.json、dashboard_overrides.toml、
│                          #   .circuit_state.json、learnings/、eval_jobs/
├── monitor.py             # Herdr TUI ヘルス ダッシュボード
├── docs/                  # architecture.ja.md、skills-and-operations.ja.md、upgrade-notes.md
├── .secrets.toml          # ランタイム設定（モデル チェーン、フォールバック、タイムアウト、GitHub App 認証情報）
├── requirements.txt       # Python 依存関係
└── README.md              # このファイル
```

## インストールと実行

```bash
# 仮想環境を作成して有効化する
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

# Rust ネイティブ コアをビルドする
cd native_rust
cargo build --release
cd ..

# ランタイムを設定する
# .secrets.toml を編集し、モデル、フォールバック モデル、タイムアウト、言語、GitHub App 認証情報を設定する。
# 実際の API キーや秘密鍵はコミットしない。

# Webhook サーバーを実行する
export PORT=3000
python3 -m pr_agent.servers.github_app
```

### systemd サービス

`pr-agent.service`（有効化済み）として実行されます。

```ini
[Unit]
Description=Qodo PR-Agent Webhook Server
After=network.target

[Service]
Type=simple
ExecStart=/usr/sbin/chroot /opt/devbox /bin/bash -c "cd /opt/AI-Review && source venv/bin/activate && export PORT=3000 && exec python3 -m pr_agent.servers.github_app"
Restart=always
RestartSec=5
Environment=PORT=3000

[Install]
WantedBy=multi-user.target
```

次のコマンドで管理します。

```bash
sudo systemctl start pr-agent
sudo systemctl status pr-agent
sudo journalctl -u pr-agent -f
```

### ヘルス モニター

`monitor.py` で Herdr TUI ヘルス ダッシュボードを実行します。

```bash
python3 monitor.py
```

ダッシュボードはサービス実行状態（PID、CPU、メモリ、稼働時間）、ポート 3000 / nginx 80 / 9Router 20128 の正常性、アクティブ モデル、フォールバック、AI タイムアウト、言語、および `pr-agent.log` からの最近のレビュー アクティビティを表示します。

### 運用ダッシュボード（`/dashboard/`）

FastAPI が `web/`（`index.html`、`app.js`、`app.css`）の vanilla JS SPA を `/dashboard` で配信し、`/api/dashboard/` 配下に JSON API を提供します。`http://localhost:3000/dashboard/`（ポート 3000 をトンネル/フォワード）で開きます。nginx は `/dashboard` と `/api/dashboard` をプロキシしないためホスト上でのみ到達可能で、唯一の例外は SSE ログ ストリーム `/api/v1/logs/stream`（`/api/v1/` 配下のためプロキシされ、Stream ビューが使用）です。

| エンドポイント | 用途 |
|---|---|
| `GET /api/dashboard/overview` | サービス バイタル: 稼働時間、ログ サイズ、モデル チェーン状態、最近のカウント |
| `GET /api/dashboard/activity` | `pr-agent.log` からパースしたレビュー イベント末尾 + コマンド別カウント |
| `GET /api/dashboard/queue` | 保留/実行中レビュー キューの状態 |
| `GET /api/dashboard/circuits` | モデルごとのサーキット ブレーカー状態 |
| `GET /api/dashboard/models` | モデル チェーン + ゲートウェイ ヘルス |
| `GET /api/dashboard/runs` | `repo_memory/review_runs.jsonl` の構造化実行履歴 |
| `GET /api/dashboard/analytics` | 実行履歴の集計メトリクス（成功率、重大度、所要時間） |
| `GET /api/dashboard/eval`、`POST /api/dashboard/eval/run`、`GET /api/dashboard/eval/jobs` | 評価ステータス、オンデマンド実行、非同期ジョブ一覧 |
| `GET /api/dashboard/benchmarks` | ベンチマーク実行履歴 |
| `GET /api/dashboard/settings`、`GET /api/dashboard/settings/schema`、`POST /api/dashboard/settings` | 設定ビューア/エディタ。書き込みは `repo_memory/dashboard_overrides.toml` に永続化 |
| `GET /api/v1/logs/stream`（SSE） | ライブ サービス ログ ストリーム（Stream ビュー） |

UI 機能: repo+PR でグループ化した PR 受信トレイ、レビュー詳細ルート `#/reviews/<repo>/<pr>`（ファインディング表示と PR イベント タイムライン）、⌘K コマンド パレット、`?` ショートカット シート、`g`+文字 / `1`–`6` セクション ジャンプ、`/` フィルタ フォーカス、EN/VI i18n（約 290 キー）、スキーマ駆動フォームの設定エディタ、フィルタ/一時停止付きライブ Stream ビュー。読み取り応答はファイル `(size, mtime)` + TTL キャッシュでメモ化されます。

`POST /api/dashboard/settings` が唯一の書き込み パスです: ホワイトリストの非シークレット キーのみを受け付け、シークレット形状のフィールド名を除外し、`repo_memory/dashboard_overrides.toml` — `pr_agent/config_loader.apply_dashboard_overrides` がマージする Dynaconf 最終優先レイヤー — に書き込みます。各書き込み後にライブ再適用されるため再起動は不要です。

### レビューの再トリガー

PR にレビュー コメント `@shino-review review` を投稿するか、`/retrigger` Webhook エンドポイントを開きます。

```text
/retrigger?repo=<owner>/<repo>&pr=<PR_NUMBER>
```

PR レビュー概要の再トリガー バッジ（ダーク/ライト SVG バッジ）がこのエンドポイントにリンクします。ダッシュボードのコマンド パレットからも一括再トリガーが可能です。

## 設定（.secrets.toml）

構造のサンプル（実際の API キーや秘密鍵はここに保存しない）:

```toml
[config]
ai_timeout = 180
response_language = "vi"
model = "openai/tokenrouter/deepseek/deepseek-v4.1-flash-1017-free"
fallback_models = [
    "openai/openrouter/nvidia/nemotron-3-ultra-550b-a55b:free",
    "openai/openrouter/baidu/ernie-5.5-flash-preview:free",
    "openai/openrouter/nvidia/nemotron-3.5-super-vl:free",
    "openai/openrouter/nvidia/nemotron-3.5-lightning:free",
    "openai/openrouter/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
    "openai/openrouter/google/gemma-4-31b-it:free",
    "openai/openrouter/google/gemma-4-26b-a4b-it:free",
]
# model_weak は未設定: 軽量パスはプライマリ→フォールバック チェーンを使用
custom_model_max_tokens = 28000
num_retries = 0
retry_same_model_on_timeout = false
max_skills_tokens = 10000

[openai]
key = "<REDACTED>"
api_base = "http://127.0.0.1:20128/v1"

[github]
deployment_type = "app"
app_id = 5611054
installation_id = 178546449
webhook_secret = "<REDACTED>"
user_token = ""
private_key = """
-----BEGIN RSA PRIVATE KEY-----
<REDACTED>
-----END RSA PRIVATE KEY-----
"""

[pr_reviewer]
inline_key_issues = true
persistent_inline_comments = true
final_update_message = false
enable_large_pr_chunking = true
max_number_of_calls = 5
num_max_findings = 3
finding_verification_enabled = true
finding_verification_batch_size = 15
finding_verification_timeout_seconds = 120
finding_verification_total_timeout_seconds = 180
finding_confidence_threshold = 0.4
finding_confidence_action = "demote"
chunk_prior_findings_summary = true
semantic_chunking = false
enable_review_skip = true
learnings_enabled = true
repo_instructions_enabled = true
resolve_fixed_review_threads = true
resolve_fixed_review_threads_max = 20
review_status_check_enabled = false
outdated_rate_footer_enabled = false
fix_commit_enabled = false
# AtoZ 機能フラグ（Webhook 側の自動化、下記フラグ表を参照）:

[github_app]
delta_review_enabled = false
auto_approve_enabled = false
auto_approve_max_severity = "P3"
auto_approve_repos = []

[skills]
enabled = true
paths = ["/opt/AI-Review/skills", "skills"]
max_skills_tokens = 8000
```

`<REDACTED>` はランタイム時に実際の値に置き換えます。実際のキーはコミットしないでください。

### 機能フラグ（新しい自動化サーフェス）

すべてのフラグは `pr_agent/settings/configuration.toml` にあり、公開側フラグは `[pr_reviewer]`、Webhook 側の自動化は `[github_app]` セクションに属します。いずれもフェイル オープンで、以下に示す保守的な既定値です。

| フラグ | 既定値 | 動作 |
|---|---|---|
| `delta_review_enabled` | `false` | `synchronize` 時に compare API で最終レビュー済み head SHA 以降に変更されたファイルのみに `/review` をスコープ。ウォーターマークは `repo_memory/delta_state.json`。失敗時は常にフル レビューへフォールバック。 |
| `repo_instructions_enabled` | `true` | PR ベース ref から `.shino-review.md` / `.github/shino-review.md` / `AGENTS.md` / `CLAUDE.md`（先勝ち、約 8 KB）を untrusted な `REPO INSTRUCTIONS` コンテキストとして注入。 |
| `resolve_fixed_review_threads` | `true` | 後続の完全レビュー 実行で RESOLVED と判定されたファインディングを載せた GitHub レビュースレッドを自動解決。GraphQL バッチ、ベスト エフォート。 |
| `resolve_fixed_review_threads_max` | `20` | 1 実行あたりのスレッド解決上限。`0` で無効。 |
| `review_status_check_enabled` | `false` | 各実行後に PR head SHA へ `ai-review/shino` コミット ステータスを投稿（成功 = ファインディング サマリ、失敗 = レビュー エラー）。GitHub のみ、ベスト エフォート。 |
| `outdated_rate_footer_enabled` | `false` | 公開レビューのフッターに解決済みファインディング割合を追記。`OUTDATED_RATE` ログ行はどちらにせよ出力されます。 |
| `fix_commit_enabled` | `false` | 整形式の ```` ```suggestion ```` フェンスをインライン コメントに保持し、GitHub ネイティブの「Commit suggestion」ボタンを有効化。GitHub のみ。修正を捏造しません。 |
| `auto_approve_enabled` | `false` | 公開成功後、すべてのゲートを満たす場合のみ PR を承認: P0/P1 ファインディングなし、残り全ファインディングが検証器 CONFIRMED かつ `auto_approve_max_severity`（既定 `P3`）以下、非ドラフト、`auto_approve_repos` 許可リスト内（空 = 全リポジトリ）、レート制限（1 承認/リポジトリ/時間、`repo_memory/auto_approve_state.json` に永続化）。スキップ/増分/失敗レビューは決して承認しません。 |
| ダッシュボード設定 | — | `POST /api/dashboard/settings` がホワイトリスト済み非シークレット キーを `repo_memory/dashboard_overrides.toml` に書き込み、再起動なしでライブ適用される Dynaconf 最終優先レイヤー。 |

ツリー内の関連オプトアウト: `persistent_finding_state`、`learnings_enabled`（チーム フィードバックの捕捉/注入）、`resolve_outdated_inline_threads`、`auto_resolve_fixed_inline_threads`、`publish_error_details`。

## repo_memory ファイル

`repo_memory/`（`AI_REVIEW_REPO_MEMORY` でルート変更可）は実行時状態の置き場です。

| ファイル/ディレクトリ | 内容 |
|---|---|
| `<owner>_<repo>/feedback.jsonl` | リポジトリ別の学習済み不変条件（レビューフィードバックから蒸留、注入前にサニタイズ） |
| `learnings/<owner>__<repo>.jsonl` | PR-Agent の公開コメントへの人間の返信を保存（`learnings_enabled`、TEAM FEEDBACK セクションとして bounded に注入） |
| `review_runs.jsonl` | 完了/失敗した各コマンド実行の構造化レコード（上限超過時は最古半分をアトミックに切り詰め） |
| `failure_alerts.json` | repo+PR ごとの連続失敗カウンタとアラート スロットル状態 |
| `delta_state.json` | PR ごとの最終レビュー済み head SHA（デルタ レビューのウォーターマーク） |
| `auto_approve_state.json` | オート アプルーブの承認時刻（リポジトリごと 1 時間 1 回のレート制限） |
| `dashboard_overrides.toml` | ダッシュボード設定書き込みの最終優先オーバーライド レイヤー |
| `.circuit_state.json` | モデルごとのサーキット ブレーカー永続状態（`SHINO_CIRCUIT_STATE_FILE` で変更可） |
| `eval_jobs/` | ダッシュボードから起動した評価ジョブのログ |

## 環境変数

| 変数 | 既定値 | 用途 |
|---|---|---|
| `SHINO_REVIEW_CI_GATE` | `off`（次に `[config].ci_gate`） | `off`/`findings`/`strict` — `review`/`review_pr` 出力を終了コード 0/2/8 にマッピング。`SHINO_REVIEW_SCORE_FLOOR`（既定 50）がハード フェイルのスコア下限を設定します。 |
| `SHINO_OPENROUTER_DATA_COLLECTION` | `deny` | OpenRouter `provider.data_collection` ポリシー。`allow` でプロバイダ トレーニング利用を許可。 |
| `SHINO_LLM_NUM_RETRIES` | `[config].num_retries`、次に `1` にフォールバック | 呼び出しごとのクライアント リトライ。LiteLLM クライアント リトライがハンドラのリトライ ループを乗算しないよう上限を設けます。 |
| `SHINO_STATIC_TRIAGE` | `off` | オプトイン リンター トリアージ（`pr_agent/algo/static_triage.py`）。レビューパイプラインへの統合はまだです。関連設定: `SHINO_STATIC_TRIAGE_TOOLS`、`_TIMEOUT`、`_BUDGET`、`_MAX_FILES`、`_MAX_FINDINGS`、`_PROMPT_CHARS`、`_LINE_TOLERANCE`、`_OVERLAP`。 |
| `AI_REVIEW_REPO_MEMORY` | リポジトリ相対 `repo_memory/` | リポジトリ別 `feedback.jsonl` 学習済み不変条件、`.circuit_state.json`、`review_runs.jsonl`、`failure_alerts.json`、`delta_state.json`、`dashboard_overrides.toml`、`auto_approve_state.json` のルート ディレクトリ。 |
| `SHINO_CIRCUIT_STATE_FILE` | `<repo_memory>/.circuit_state.json` | モデルごとのサーキット ブレーカー永続化ファイル。`SHINO_CIRCUIT_PERSIST=0` で永続化を無効化。 |
| `AI_REVIEW_LOG_PATH` | 候補リストから自動解決 | サービス ログの明示パス（ダッシュボード tail + ローテーション ガード + SSE ストリームが使用）。 |
| `AI_REVIEW_LOG_MAX_BYTES` | `52428800`（50 MiB） | ログ ローテーションのサイズ上限。`0` 以下でローテーション無効。 |
| `AI_REVIEW_LOG_BACKUPS` | `3` | 保持するローテーション済みコピー数（`pr-agent.log.1`〜`.N`）。 |
| `AI_REVIEW_LOG_ROTATION_INTERVAL` | `60`（秒） | ローテーション チェックの間隔。 |

## 評価（`evals/`）

- `evals/runner.py` — 日次実パイプライン 評価: 各コーパス ケースを実パイプライン（`pr_agent/cli.py --diff-file ... review`、plain-diff プロバイダ）で実行し、`evals/history/eval-*.json` に出力します。`--check-baseline` は実行メトリクスを `evals/baseline.json`（メトリクスごとの許容誤差と min/max 方向）と比較し、回帰時に exit 1。`--update-baseline` は意図的なアップグレード後に `metrics` セクションを書き換えます。`--dry-run` で GitHub issue 作成を抑止、`--no-llm` でコーパス 差分のパーサー 検証のみ（LLM/judge 呼び出しなし）、`--case ID` でケース絞り込み、`--corpus PATH` で別コーパスを指定できます。
- `evals/baseline.json` — コミット済みベースライン メトリクス + 許容誤差。夜間 `eval.yml` ワークフローが self-hosted `ai-review` ランナーで `runner.py --dry-run --check-baseline` を実行（cron `17 2 * * *`）するため、パイプラインの回帰はスケジュール ワークフローを失敗させます。
- `evals/corpus/` — `review_cases.json`（標準コーパス）と `review_cases_hard.json`（24 の難ケース、`--corpus` で選択）。`gen_hard_cases.py` が実際の修正差分からハード コーパスを再生成します。
- `evals/case_runner.py` — Node エンジンが使用する単一ケース ブリッジ。
- `evals/judge.py` — 証拠キャップ付き LLM ジャッジ: 差分の具体的証拠（ファイル パス、識別子、呼び出し）を引用しない PASS 判定はキャップされます。
- `evals/harness_eval.js` — ジャッジ付きドライバ（`evals/specs/ai-review-pipeline.json` 向け）。ローカル ゲートウェイを呼ぶ judgeFn を注入し、`evals/runs/<ts>/summary.json` に出力します。
- `evals/specs/` — アップグレード モジュールを固定する構造的不変条件スイート（モデル チェーン、レビューフック、検証器、ファジー重複排除、差分秘匿、配線）。外部 eval エンジン（`/opt/devbox/root/.claude/evals/runner.js`、`harness_eval.js` が参照）経由で実行します。`evals/cases/` が差分とグラウンド トゥルースを保持します。
- ダッシュボードの eval エンドポイントは runner ステータス/ジョブを表示し、`POST /api/dashboard/eval/run` が実行をトリガー、`GET /api/dashboard/eval/jobs` が非同期ジョブ状態をポーリングします（レコードは `repo_memory/eval_jobs/`）。

### ベースライン ゲート

```bash
# 実パイプライン評価 + ベースライン回帰チェック（回帰時 exit 1）
venv/bin/python evals/runner.py --check-baseline
# ハード コーパスで実行
venv/bin/python evals/runner.py --corpus evals/corpus/review_cases_hard.json --check-baseline
# 意図的な改善後にベースラインを更新
venv/bin/python evals/runner.py --update-baseline
```

ゲート対象メトリクス（`evals/baseline.json["metrics"]`）: `recall_rate`（低下許容 0.05）、`average_judge_score`（低下許容 0.3）、`false_positives`（増加 0）、`total_p1`（減少 0）。ジャッジの証拠キャップにより、差分の具体的証拠を `reason` に引用しない overall ≥ 4.5 の PASS 判定は 4.0 にキャップされます。
