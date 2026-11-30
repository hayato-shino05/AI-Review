# Shino AI Review（PR-Agent カスタム エンジン）

Qodo PR-Agent をカスタマイズした自動 AI コード レビューです。`ja`、`vi`、`en` の 3 か国語レビュー、GitHub App と RS256 トークン認証、Greptile PR 本文レビュー ブロックと Cubic XML 違反レビュー要約によるベンチマーク形式の出力に加え、強化されたレビューパイプライン（全エントリ ポイントへのエリート レビュー指示、2 パス ファインディング検証器、信頼度ゲーティング、ファジー重複排除、プロンプト用シークレット秘匿、変更なしスキップ、CI 重大度ゲート）をサポートします。

## INDEX

- [概要](#概要)
- [アーキテクチャ](#アーキテクチャ)
- [主な機能](#主な機能)
- [ディレクトリ構造](#ディレクトリ構造)
- [インストールと実行](#インストールと実行)
- [systemd サービス](#systemd-サービス)
- [ヘルス モニター](#ヘルス-モニター)
- [レビューの再トリガー](#レビューの再トリガー)
- [設定（.secrets.toml）](#設定-secretstoml)
- [環境変数](#環境変数)
- [評価（evals/）](#評価evals)

## 概要

Shino AI Review は、FastAPI と `uvloop`/`httptools` で構築した GitHub App Webhook サーバーです。Rust ネイティブ コア（`libshino_native.so`）、OpenRouter `:free` モデル チェーン、9Router モデル ゲートウェイをバックエンドに持ちます。プルリクエストを「基準」と「仕様適合」の 2 軸で分離監査し、3 層懐疑フィルタ、パスベース ルール検出、リンクされた Issue コンテキスト、校正済み信頼度スコア、大規模 PR のリスク優先順位チャンク処理、生成→検証レビュー ループを用いてレビューします。レビュー結果は、持続的な GitHub プルリクエスト レビューとしてインライン コメントとインタラクティブな再トリガー バッジと共に公開されます。

## アーキテクチャ

- **FastAPI + uvloop/httptools**: 非同期 Webhook サーバー。GitHub Webhook を `/api/v1/github_webhooks` で受け、`/retrigger` エンドポイントを提供します。ポート 3000 で gunicorn が動作し、nginx がポート 80 でプロキシします。
- **Rust ネイティブ コア**（`native_rust/` → `libshino_native.so` 経由で `rust_accel.py`）: ctypes ラッパーで純粋 Python フォールバックを備えます。`shino_score_file`（リスク優先順位スコアリング）、`shino_estimate_tokens`、`shino_repair_yaml`（ネイティブ YAML 自動修復）、`shino_extract_defs`（シンボル/定義抽出）を公開します。
- **9Router**（`model_routing.py` + `.secrets.toml` モデル チェーン）: OpenRouter `:free` モデル間のフェイル ファスト フォールバック。プライマリ `nemotron-3-ultra-550b-a55b:free`、続いて ernie-5.5-flash-preview、nemotron-3.5-super-vl、nemotron-3.5-lightning、nemotron-3-nano-omni-30b-a3b-reasoning（軽量パス用 `model_weak`）、gemma-4-31b-it、gemma-4-26b-a4b-it。`retry_same_model_on_timeout = false`。`model_routing.py` は差分ハンク/ファイル数の制限に基づき、小規模 PR を安価なプライマリ モデルにルーティングします。
- **エリート レビュー アップグレード**（`pr_agent/servers/review_upgrade.py`）: `INSTRUCTIONS_VI/JA/EN` ブロック — 4 段階トリアージ、重大度ラダー、証拠ラベル、誤検知禁止不変条件、エンジン描画 YAML 出力コントラクト — をすべてのレビュー エントリ ポイント（Webhook、`/retrigger`、CLI、Rust ゲートウェイ）で `pr_agent/agent/pr_agent.py::_apply_review_upgrade_for_command` 経由で適用します。学習済みリポジトリ不変条件は `repo_memory/<repo>/feedback.jsonl` から蒸留され、注入前にサニタイズされます（untrusted ラベル、指示オーバーライド/ロール偽装の除去）。
- **ファインディング検証器 + 信頼度ゲーティング**（`pr_agent/algo/finding_verifier.py`、`pr_agent/tools/pr_reviewer.py`）: 2 回目の安価モデル（`model_weak`）パスが各主要ファインディングを差分と照合し、反証優先ルーブリックで 0〜1 の信頼度を付与、REFUTED を公開前に除外。エラー時はフェイル オープン（合計 180 秒デッドライン）。`finding_confidence_threshold`（既定 0.4）未満のファインディングは `finding_confidence_action` に従い `[Informational]` に降格または削除されます。
- **ファジー重複排除**（`pr_agent/algo/fuzzy_dedup.py`、`inline_comment_dedup.py`）: トークン Jaccard ≥ 0.63、同一ファイル ±40 行以内、共有トークン ≥ 4。`key_issue` と `suggestion` のフィンガープリント種別は相互に抑制しません。すべての抑制はログに記録されます。
- **差分シークレット秘匿**（`pr_agent/algo/diff_redaction.py`）: プロバイダ キー接頭辞、引用/非引用のシークレット代入、Bearer トークン、資格情報付き接続文字列、PEM 秘密鍵ブロックを LLM 到達前に `[REDACTED]` へ置換。行数保存のためハンク ヘッダーと行番号が有効なままです。すべてのプロンプト組立ポイントと `pr_line_questions` に適用されます。
- **変更なしスキップ + サーキット ブレーカー + リポジトリ メモリ**（`pr_agent/algo/review_fingerprint.py`、`circuit_state.py`、`repo_memory.py`）: PR 自身の差分コンテンツ フィンガープリント（ハンク ヘッダーとコンテキスト行を除外）が一致する場合、自動トリガーのレビューをスキップ。手動実行は決してスキップしません。モデルごとのサーキット ブレーカーは `$SHINO_CIRCUIT_STATE_FILE`（既定 `<repo_memory>/.circuit_state.json`）でプロセス間永続化。リポジトリ メモリの場所は `AI_REVIEW_REPO_MEMORY` で解決します。
- **コンテキスト エンリッチメント**（`shino_context_enricher.py`）: パスベース ルール検出（`.shino/rules.yaml`、`.coderabbit.yaml`、`.greptile/rules.md`）、リンクされた Issue コンテキスト（`Closes #N` → 受容基準）、開発者フィードバック学習（誤検出 / 意図的抑制）、校正済み信頼度スコア（1/5 から 5/5 まで）、実際の差分サマリ。単発・チャンク両方のレビュー パスで実行されます。
- **チャンク レビュー**: 逐次チャンク ループに `<already_found_findings>` ローリング サマリ（untrusted ラベル付き）を持ち、後続チャンクが先行ファインディングを繰り返さないようにします。`semantic_chunking`（既定オフ）でインポート連結ファイルを連続配置。Rust ネイティブ `shino_score_file` がリスク順にソートします。
- **静的トリアージ（オプトイン、未配線）**（`pr_agent/algo/static_triage.py`）: `SHINO_STATIC_TRIAGE`（既定オフ）でゲートされる独立リント トリアージ モジュール。15 のリンター統合（ruff、bandit、flake8、pylint、mypy、eslint、tsc、semgrep、phpcs、phpstan、shellcheck、rubocop、golangci-lint、clang-tidy、clang-format）。レビューパイプラインへの統合はまだです。
- **CI 重大度ゲート**（`pr_agent/cli.py`）: `SHINO_REVIEW_CI_GATE=off|findings|strict` がレビュー出力を終了コード 0（合格）/2（実行可能ファインディング）/8（ハード フェイル）にマッピングします。既定オフ。
- **3 層懐疑フィルタ**: 差分ライン接地 / ハルシネーション フィルタ、重複排除、Chill/Balanced/Assertive プロファイル ノイズ フィルタ、開発者抑制。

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

## ディレクトリ構造

```
/opt/AI-Review/
├── pr_agent/
│   ├── algo/              # shino レビュー エンジン: rust_accel、model_routing、shino_context_enricher、git_patch_processing、
│   │                      #   review_merge、finding_verifier、fuzzy_dedup、diff_redaction、review_fingerprint、
│   │                      #   circuit_state、repo_memory、static_triage、chunk_context など
│   ├── servers/           # Webhook サーバー: github_app.py（FastAPI + /retrigger）、review_upgrade.py（エリート
│   │                      #   指示 + 学習済み不変条件）、gunicorn_config.py など
│   ├── agent/             # PRAgent オーケストレーション + CLI レビュー アップグレード フック
│   ├── git_providers/     # GitHub/GitLab/Bitbucket/Azure DevOps プロバイダ
│   └── ...
├── native_rust/           # Rust ネイティブ コア（Cargo.toml、src/lib.rs、target/release/libshino_native.so）
├── rust_gateway/          # Rust Webhook/再トリガー ゲートウェイ（`pr-agent review` CLI を起動）
├── skills/                # shino-review、architecture-standards、security-hardening スキル
├── evals/                 # 評価ハーネス: runner.py、case_runner.py、judge.py、harness_eval.js、specs/、cases/
├── repo_memory/           # リポジトリ別学習済み不変条件 + feedback.jsonl + .circuit_state.json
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

### レビューの再トリガー

PR にレビュー コメント `@shino-review review` を投稿するか、`/retrigger` Webhook エンドポイントを開きます。

```text
/retrigger?repo=<owner>/<repo>&pr=<PR_NUMBER>
```

PR レビュー概要の再トリガー バッジ（ダーク/ライト SVG バッジ）がこのエンドポイントにリンクします。

## 設定（.secrets.toml）

構造のサンプル（実際の API キーや秘密鍵はここに保存しない）:

```toml
[config]
ai_timeout = 180
response_language = "vi"
model = "openai/openrouter/nvidia/nemotron-3-ultra-550b-a55b:free"
fallback_models = [
    "openai/openrouter/baidu/ernie-5.5-flash-preview:free",
    "openai/openrouter/nvidia/nemotron-3.5-super-vl:free",
    "openai/openrouter/nvidia/nemotron-3.5-lightning:free",
    "openai/openrouter/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
    "openai/openrouter/google/gemma-4-31b-it:free",
    "openai/openrouter/google/gemma-4-26b-a4b-it:free",
]
model_weak = "openai/openrouter/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free"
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
num_max_findings = 6
finding_verification_enabled = true
finding_verification_batch_size = 15
finding_verification_timeout_seconds = 120
finding_verification_total_timeout_seconds = 180
finding_confidence_threshold = 0.4
finding_confidence_action = "demote"
chunk_prior_findings_summary = true
semantic_chunking = false
enable_review_skip = true

[skills]
enabled = true
paths = ["/opt/AI-Review/skills", "skills"]
max_skills_tokens = 8000
```

`<REDACTED>` はランタイム時に実際の値に置き換えます。実際のキーはコミットしないでください。

## 環境変数

| 変数 | 既定値 | 用途 |
|---|---|---|
| `SHINO_REVIEW_CI_GATE` | `off`（次に `[config].ci_gate`） | `off`/`findings`/`strict` — `review`/`review_pr` 出力を終了コード 0/2/8 にマッピング。`SHINO_REVIEW_SCORE_FLOOR`（既定 50）がハード フェイルのスコア下限を設定します。 |
| `SHINO_OPENROUTER_DATA_COLLECTION` | `deny` | リクエストに送信する OpenRouter `provider.data_collection` ポリシー。`allow` でプロバイダ トレーニング利用を許可。 |
| `SHINO_LLM_NUM_RETRIES` | `[config].num_retries`、次に `1` にフォールバック | 呼び出しごとのクライアント リトライ。LiteLLM クライアント リトライがハンドラのリトライ ループを乗算しないよう上限を設けます。 |
| `SHINO_STATIC_TRIAGE` | `off` | オプトイン リンター トリアージ（`pr_agent/algo/static_triage.py`）。レビューパイプラインへの統合はまだです。関連設定: `SHINO_STATIC_TRIAGE_TOOLS`、`_TIMEOUT`、`_BUDGET`、`_MAX_FILES`、`_MAX_FINDINGS`、`_PROMPT_CHARS`、`_LINE_TOLERANCE`、`_OVERLAP`。 |
| `AI_REVIEW_REPO_MEMORY` | リポジトリ相対 `repo_memory/` | リポジトリ別 `feedback.jsonl` 学習済み不変条件と `.circuit_state.json` のルート ディレクトリ。 |
| `SHINO_CIRCUIT_STATE_FILE` | `<repo_memory>/.circuit_state.json` | モデルごとのサーキット ブレーカー永続化ファイル。`SHINO_CIRCUIT_PERSIST=0` で永続化を無効化。 |

## 評価（`evals/`）

- `evals/runner.py` — デイリー 評価: 各コーパス ケースを実パイプライン（`pr_agent/cli.py --diff-file ... review`、plain-diff プロバイダ）で実行し、`evals/history/eval-*.json` に出力します。
- `evals/case_runner.py` — Node エンジンが使用する単一ケース ブリッジ。
- `evals/harness_eval.js` — `evals/specs/ai-review-pipeline.json` のジャッジ ドライバ。ローカル ゲートウェイを呼ぶ judgeFn を注入し、`evals/runs/<ts>/summary.json` に出力します。
- `evals/specs/` — アップグレード モジュールを固定する構造的不変条件スイート（モデル チェーン、レビューフック、検証器、ファジー重複排除、差分秘匿、配線）。外部 eval エンジン（`harness_eval.js` が参照する `/opt/devbox/root/.claude/evals/runner.js`）経由で実行します。`evals/cases/` と `evals/corpus/` が差分とグラウンド トゥルースを保持します。
