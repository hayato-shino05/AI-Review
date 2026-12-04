# スキルと運用

リポジトリ スキル（`/opt/AI-Review/skills/`）の構成と、Shino AI Review の日常運用手順を説明します。

## リポジトリ スキル

3 つのスキルが `/opt/AI-Review/skills/` に配置され、`[skills].paths` 経由でレビュー プロンプトに注入されます（`[skills].enabled` / `max_skills_tokens` で制御）。

### shino-review

`/opt/AI-Review/skills/shino-review/` に配置されます。

- `SKILL.md`: スキル定義（v2.2.0）。`/shino-review` スラッシュ コマンドの説明、2 軸分離監査（Axis 1: 基準/クリーン コード、Axis 2: 仕様適合）、レビュー ループ ガバナンス（最大 3 ラウンド ハード ストップ、ラウンド 2 以降は修正差分のみのスコープ レビュー）、信頼度キャリブレーション、ネガティブ アンカリング表（アンチパターン不変条件）を定義します。重大度ラダー、4 段階トリアージ、証拠ラベル、Fowler 臭、5 問テスト ゲートはエリート レビュー指示（`pr_agent/servers/review_upgrade.py`）が規定するため、ここでは重複記述しません。
- `advanced/review-templates.md`: Markdown レポート テンプレート、Camo / Shields.io SVG バッジ形式、構造化 XML 違反タグ、AI コーディング サブエージェント向け修復プロンプト テンプレート。
- `advanced/graphql-queries.md`: GitHub プルリクエスト レビュー スレッドの取得、単一スレッド解決、スレッドへの返信、エイリアスを用いた一括スレッド解決の GraphQL クエリと変換。

スキル キャッシュは `node tools/sync-skills.js` で再インデックス化します。

### architecture-standards

`/opt/AI-Review/skills/architecture-standards/SKILL.md`（v1.0.0、`alwaysApply: true`）。ローカル ハーネスの `rules/standards.md` + `rules/execution.md` から抽出したアーキテクチャ/テスト/並行性/実行ワークフロー/コード レビュー ガバナンス基準をパッケージ化しています。Single Responsibility、関心の分離、単一情報源、KISS/YAGNI/DRY、canonical owner 表などを含みます。

### security-hardening

`/opt/AI-Review/skills/security-hardening/SKILL.md`（v1.0.0、`alwaysApply: true`）。同じく `standards.md`/`execution.md` 由来のセキュリティ基準をパッケージ化しています。境界での入力検証、OWASP 対策、SQL インジェクション防止、Row-Level Security (RLS)、volatile publication 緩和、トークン漏洩防止、セキュリティ境界を含みます。

## 運用手順

### サービスの起動と停止

```bash
sudo systemctl start pr-agent
sudo systemctl stop pr-agent
sudo systemctl restart pr-agent
sudo systemctl status pr-agent
```

### ログの確認

```bash
sudo journalctl -u pr-agent -f
```

レビュー ログは `/opt/AI-Review/pr-agent.log` に出力されます。50 MiB（`AI_REVIEW_LOG_MAX_BYTES`）を超えると `pr-agent.log.1`〜`.3`（`AI_REVIEW_LOG_BACKUPS`）へ copytruncate ローテーションされ、アクティブ ファイルのパスは維持されます。監視対象パスは `AI_REVIEW_LOG_PATH` で変更できます。

### 運用ダッシュボード

`http://localhost:3000/dashboard/`（ポート 3000 のトンネル/フォワード）で運用コンソールを開きます。localhost 向けで、nginx は `/dashboard` と `/api/dashboard` をプロキシしないため公開面には出ません。例外は SSE ログ ストリーム `/api/v1/logs/stream`（`/api/v1/` 配下のためプロキシされ、Stream ビューが使用）です。

- PR 受信トレイ/詳細: PR ごとのイベントと実行履歴（`repo_memory/review_runs.jsonl` 由来）、フィルタは URL ハッシュに永続化。
- ⌘K / Ctrl-K コマンド パレット: ナビゲーションと一括再トリガー。
- モデル チェーン / サーキット ブレーカー / ベンチマーク / 評価ジョブ タブ。
- 設定タブ: ホワイトリスト済みキーを `repo_memory/dashboard_overrides.toml` に保存（`POST /api/dashboard/settings`）。シークレット形状キーは拒否されます。書き込みは新規リクエストに即時反映、インポート時定数は再起動まで旧値です。
- JSON API は `/api/dashboard/` 配下。読み取りはパース キャッシュ + 5 秒 TTL キャッシュの 2 層です。

### repo_memory ファイルの意味

| ファイル/ディレクトリ | 意味 |
|---|---|
| `<owner>_<repo>/feedback.jsonl` | リポジトリ別の学習済み不変条件（レビューフィードバックから蒸留、注入前にサニタイズ） |
| `learnings/<owner>__<repo>.jsonl` | 公開レビュー コメントへの人間の返信（`learnings_enabled`、TEAM FEEDBACK として bounded 注入） |
| `review_runs.jsonl` | 各コマンド実行の構造化レコード（ダッシュボードの実行履歴のソース） |
| `failure_alerts.json` | repo+PR ごとの連続失敗カウンタ。3 連続失敗かつ 6 時間経過で集約通知が due |
| `delta_state.json` | PR ごとの最終レビュー済み head SHA（`delta_review_enabled` のウォーターマーク） |
| `auto_approve_state.json` | オート アプルーブ承認時刻（リポジトリごと 1 時間 1 回） |
| `dashboard_overrides.toml` | ダッシュボード設定書き込みの最終優先オーバーライド |
| `.circuit_state.json` | モデルごとのサーキット ブレーカー永続状態 |
| `eval_jobs/` | ダッシュボード起動の評価ジョブ ログ |

ルートは `AI_REVIEW_REPO_MEMORY` で変更できます。

### ヘルス モニターの実行

```bash
python3 monitor.py
```

ポート 3000、nginx（ポート 80）、9Router（ポート 20128）の正常性と、サービスの稼働状態をリアルタイムで確認できます。

### レビューの再トリガー

プルリクエストに `@shino-review review` とコメントするか、`/retrigger?repo=<owner>/<repo>&pr=<PR_NUMBER>` にアクセスします。

### 設定の変更

`.secrets.toml` を編集してモデル チェーン、フォールバック モデル、タイムアウト、応答言語、GitHub App 認証情報を変更します。変更後は `pr-agent` サービスを再起動して反映させます。

### パイプライン チューニング（環境変数 / 設定キー）

| 項目 | 場所 | 既定 |
|---|---|---|
| CI 重大度ゲート | `SHINO_REVIEW_CI_GATE`（または `[config].ci_gate`） | `off` → 終了コード 0/2/8 |
| OpenRouter データ収集ポリシー | `SHINO_OPENROUTER_DATA_COLLECTION` | `deny` |
| クライアント リトライ | `SHINO_LLM_NUM_RETRIES` → `[config].num_retries` → `1` | 設定依存 |
| ファインディング検証 | `[pr_reviewer].finding_verification_*` | 有効、合計 180 秒 |
| 信頼度ゲート | `[pr_reviewer].finding_confidence_threshold` / `_action` | 0.4 / `demote` |
| 変更なしスキップ | `[pr_reviewer].enable_review_skip` | 有効（手動実行は常にレビュー） |
| サーキット ブレーカー永続化 | `SHINO_CIRCUIT_STATE_FILE` / `SHINO_CIRCUIT_PERSIST=0` | `<repo_memory>/.circuit_state.json` |
| リポジトリ メモリ ルート | `AI_REVIEW_REPO_MEMORY` | リポジトリ相対 `repo_memory/` |
| 静的トリアージ（未統合） | `SHINO_STATIC_TRIAGE*` | `off` |
| セマンティック チャンク | `[pr_reviewer].semantic_chunking` | `false` |
| デルタ レビュー | `[github_app].delta_review_enabled` | `false`（`synchronize` 時に前回レビュー以降の差分のみ対象、フェイル オープン） |
| リポジトリ別レビュー指示 | `[pr_reviewer].repo_instructions_enabled` | `true`（`.shino-review.md`/`.github/shino-review.md`/`AGENTS.md`/`CLAUDE.md`、先勝ち約 8 KB、untrusted 注入） |
| 修正済みスレッド解決 | `[pr_reviewer].resolve_fixed_review_threads` / `_max` | `true` / `20`（RESOLVED 判定時に `resolveReviewThread` でスレッド解決、PR-Agent 投稿分のみ） |
| コミット ステータス | `[pr_reviewer].review_status_check_enabled` | `false`（GitHub のみ、context `ai-review/shino`） |
| アウトデート率フッター | `[pr_reviewer].outdated_rate_footer_enabled` | `false`（`OUTDATED_RATE` ログ行は常時出力） |
| fix_commit サジェスチョン | `[pr_reviewer].fix_commit_enabled` | `false`（GitHub のみ、整形式 ```` ```suggestion ```` フェンスを保持してネイティブ Commit suggestion を有効化） |
| オート アプルーブ | `[github_app].auto_approve_enabled` / `_max_severity` / `_repos` | `false` / `"P3"` / `[]`（P0/P1 ブロック、ドラフト ブロック、検証器 CONFIRMED 必須、リポジトリごと 1 時間 1 回） |
| リポジトリ learnings | `[pr_reviewer].learnings_enabled` / `_max_chars` | `true` / `1500` |
| ログ ローテーション | `AI_REVIEW_LOG_PATH` / `_MAX_BYTES` / `_BACKUPS` / `_ROTATION_INTERVAL` | 50 MiB / 3 世代 / 60 秒 |
| ダッシュボード設定書き込み | `POST /api/dashboard/settings` → `repo_memory/dashboard_overrides.toml` | ホワイトリスト済み非シークレット キーのみ、新規リクエストへ即時反映 |

### 評価の実行

```bash
# ジャッジ付き実パイプライン 評価（evals/harness_eval.js、judgeFn 注入が必要）
node evals/harness_eval.js --suite ai-review-pipeline
# 日次実パイプライン 評価（evals/history/eval-*.json を出力）
venv/bin/python evals/runner.py
# ベースライン回帰ゲート付き（回帰時 exit 1）
venv/bin/python evals/runner.py --check-baseline
# ハード コーパス（24 ケース）で実行
venv/bin/python evals/runner.py --corpus evals/corpus/review_cases_hard.json --check-baseline
# 意図的な改善後にベースラインを更新
venv/bin/python evals/runner.py --update-baseline
```

ベースライン ゲート（`evals/baseline.json["metrics"]`）の対象メトリクス: `recall_rate`（低下許容 0.05）、`average_judge_score`（低下許容 0.3）、`false_positives`（増加 0）、`total_p1`（減少 0）。ジャッジには証拠キャップ（`evals/judge.py::apply_evidence_cap`）があり、差分の具体的証拠を `reason` に引用しない overall ≥ 4.5 の PASS は 4.0 にキャップされます。`--no-llm` はコーパス 差分のパーサー検証のみ（LLM/judge 呼び出しなし、history 非出力）、`--dry-run` は GitHub issue 作成を抑止します。

構造的不変条件スイート（`evals/specs/`）は外部 eval エンジン（`evals/harness_eval.js` が参照する `/opt/devbox/root/.claude/evals/runner.js`）経由で実行します。`evals/case_runner.py` は単一ケースを `pr_agent/cli.py --diff-file ... review`（plain-diff プロバイダ）で実行するブリッジです。

### Rust ネイティブ コアの再ビルド

`native_rust/src/lib.rs` を変更した場合は、次のコマンドで再ビルドします。

```bash
cd native_rust
cargo build --release
cd ..
```

ビルド成果物は `target/release/libshino_native.so` に出力され、`rust_accel.py` から読み込まれます。
