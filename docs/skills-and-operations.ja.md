# スキルと運用

shino-review スキルの構成と、Shino AI Review の日常運用手順を説明します。

## shino-review スキル

スキルは `/opt/AI-Review/skills/shino-review/` に配置されます。

- `SKILL.md`: スキル定義。`/shino-review` スラッシュ コマンドの説明、2 軸分離監査、4 段階トリアジ、レビュー ループ ガバナンス、コマンド リファレンス、修復ワークフロー（`--loop` モード）を定義します。重大度ラダー、証拠ラベル、Fowler 臭、5 問テスト ゲートはエリート レビュー指示（`pr_agent/servers/review_upgrade.py`）が規定するため、ここでは重複記述しません。
- `advanced/review-templates.md`: Markdown レポート テンプレート、Camo / Shields.io SVG バッジ形式、構造化 XML 違反タグ、AI コーディング サブエージェント向け修復プロンプト テンプレート。
- `advanced/graphql-queries.md`: GitHub プルリクエスト レビュー スレッドの取得、単一スレッド解決、スレッドへの返信、エイリアスを用いた一括スレッド解決の GraphQL クエリと変換。

スキル キャッシュは `node tools/sync-skills.js` で再インデックス化します。

同階層に `architecture-standards`（アーキテクチャ/テスト/並行性/ガバナンス基準）と `security-hardening`（OWASP、SQL インジェクション防止、RLS、トークン漏洩防止）の 2 スキルもあります。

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

レビュー ログは `/opt/AI-Review/pr-agent.log` に出力されます。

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

### 評価の実行

```bash
# ジャッジ付き実パイプライン 評価（evals/harness_eval.js、judgeFn 注入が必要）
node evals/harness_eval.js --suite ai-review-pipeline
# 日次実パイプライン 評価（evals/history/eval-*.json を出力）
venv/bin/python evals/runner.py
```

構造的不変条件スイート（`evals/specs/`）は外部 eval エンジン（`evals/harness_eval.js` が参照する `/opt/devbox/root/.claude/evals/runner.js`）経由で実行します。`evals/case_runner.py` は単一ケースを `pr_agent/cli.py --diff-file ... review`（plain-diff プロバイダ）で実行するブリッジです。

### Rust ネイティブ コアの再ビルド

`native_rust/src/lib.rs` を変更した場合は、次のコマンドで再ビルドします。

```bash
cd native_rust
cargo build --release
cd ..
```

ビルド成果物は `target/release/libshino_native.so` に出力され、`rust_accel.py` から読み込まれます。
