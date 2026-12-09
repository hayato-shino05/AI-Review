"""Unit tests for pr_agent.algo.repo_knowledge callee context (P3.7).

Run:  PYTHONPATH=<repo-root> python -m pytest tests/repo_knowledge_test.py -v

Builds a throwaway repo under tmp_path — no network, no LLM.
"""
import sys
import types
from pathlib import Path

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

import pytest  # noqa: E402

from pr_agent.algo import repo_knowledge as rk  # noqa: E402


@pytest.fixture()
def knowledge_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "repo"
    (root / "app/Services").mkdir(parents=True)
    (root / "app/Models").mkdir(parents=True)
    (root / "app/Helpers").mkdir(parents=True)
    (root / "composer.json").write_text(
        '{"autoload":{"psr-4":{"App\\\\":"app/"}}}', encoding="utf-8")
    (root / "app/Services/HoldService.php").write_text(
        "<?php\nnamespace App\\Services;\n"
        "class HoldService {\n"
        "    public static function fulfillHold($userId, $bookId) {\n"
        "        $loan = new \\App\\Models\\Loan();\n"
        "        $loan->user_id = $userId;\n"
        "        $loan->book_id = $bookId;\n"
        "        return $loan->save();\n"
        "    }\n"
        "}\n", encoding="utf-8")
    (root / "app/Models/Book.php").write_text(
        "<?php\nnamespace App\\Models;\n"
        "class Book {\n"
        "    public static function find($id) {\n"
        "        return Database::query('SELECT * FROM books WHERE id = ?', [$id]);\n"
        "    }\n"
        "}\n", encoding="utf-8")
    (root / "app/Helpers/str_random.php").write_text(
        "<?php\nnamespace App\\Helpers;\n"
        "function str_random($n = 8) {\n"
        "    return substr(bin2hex(random_bytes(16)), 0, $n);\n"
        "}\n", encoding="utf-8")
    monkeypatch.setenv(rk.ENV_ROOT, str(root))
    return root


def _diff_text(path: str, added: list[str]) -> str:
    lines = "\n".join(f"{i + 1} +{line}" for i, line in enumerate(added))
    return f"## File: '{path}'\n{lines}\n"


def _provider():
    return types.SimpleNamespace()


def _callee_section(block: str) -> str:
    marker = "CALLEE CONTEXT"
    if marker not in block:
        return ""
    return block.split(marker, 1)[1]


PHP_DIFF = [
    "<?php",
    "namespace App\\Controllers\\Api;",
    "",
    "use App\\Services\\HoldService;",
    "use App\\Models\\Book;",
    "use function App\\Helpers\\str_random;",
    "",
    "class HoldController {",
    "    public function create() {",
    "        $hold = HoldService::fulfillHold($user->id, $bookId);",
    "        $book = Book::find($bookId);",
    "        $token = str_random(16);",
    "        $when = DateTime::createFromFormat('Y-m-d', $input);",
    "        Route::get('/api/holds', 'HoldController@create');",
    "        $ghost = \\Vendor\\Lib\\Missing::go($x);",
    "    }",
    "}",
]


def test_callee_context_injected_for_repo_calls(knowledge_repo):
    block = rk.collect_repo_knowledge(
        _provider(),
        changed_paths=["app/Controllers/Api/HoldController.php"],
        diff_text=_diff_text("app/Controllers/Api/HoldController.php", PHP_DIFF),
    )
    assert block, "expected a REPO KNOWLEDGE block"
    section = _callee_section(block)
    assert section, "expected a CALLEE CONTEXT section"
    # Repo-local callees resolved and excerpted.
    assert "HoldService::fulfillHold" in section
    assert "fulfillHold($userId, $bookId)" in section
    assert "app/Services/HoldService.php" in section
    assert "Book::find" in section
    assert "app/Models/Book.php" in section
    assert "App\\Helpers\\str_random()" in section
    # Builtins/framework/external names are skipped.
    assert "DateTime" not in section
    assert "Route::" not in section
    assert "Missing" not in section
    assert "Vendor" not in section


def test_callee_context_empty_when_no_repo_calls(knowledge_repo):
    diff = [
        "<?php",
        "$x = DateTime::now();",
        "$y = strlen($x);",
        "echo $x;",
    ]
    block = rk.collect_repo_knowledge(
        _provider(),
        changed_paths=["app/Controllers/Api/Plain.php"],
        diff_text=_diff_text("app/Controllers/Api/Plain.php", diff),
    )
    # Either no block at all, or a block without a callee section.
    assert "CALLEE CONTEXT" not in block


def test_callee_context_python(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "repo"
    (root / "services").mkdir(parents=True)
    (root / "services/hold.py").write_text(
        "def fulfill_hold(user_id, book_id):\n"
        "    loan = Loan()\n"
        "    loan.user_id = user_id\n"
        "    return loan.save()\n", encoding="utf-8")
    monkeypatch.setenv(rk.ENV_ROOT, str(root))
    diff = [
        "from services import hold",
        "",
        "def create(user_id, book_id):",
        "    return hold.fulfill_hold(user_id, book_id)",
    ]
    # `hold.fulfill_hold(` is single-segment — not extracted (conservative).
    # Use a dotted module call instead.
    diff2 = [
        "import services.hold",
        "",
        "def create(user_id, book_id):",
        "    return services.hold.fulfill_hold(user_id, book_id)",
    ]
    block = rk.collect_repo_knowledge(
        _provider(),
        changed_paths=["api/holds.py"],
        diff_text=_diff_text("api/holds.py", diff2),
    )
    section = _callee_section(block)
    assert section, "expected a CALLEE CONTEXT section"
    assert "services.hold.fulfill_hold" in section
    assert "fulfill_hold(user_id, book_id)" in section
    assert "services/hold.py" in section
    # Sanity: the single-segment variant really produces no callee section.
    block1 = rk.collect_repo_knowledge(
        _provider(),
        changed_paths=["api/holds.py"],
        diff_text=_diff_text("api/holds.py", diff),
    )
    assert "CALLEE CONTEXT" not in block1


# ---------------------------------------------------------------------------
# P3.9 API ROUTE CONTEXT
# ---------------------------------------------------------------------------

@pytest.fixture()
def api_route_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "repo"
    (root / "routes").mkdir(parents=True)
    (root / "app/Http/Controllers/Api").mkdir(parents=True)
    (root / "app/Services").mkdir(parents=True)
    (root / "composer.json").write_text(
        '{"autoload":{"psr-4":{"App\\\\":"app/"}}}', encoding="utf-8")
    (root / "routes/api.php").write_text(
        "<?php\n"
        "use App\\Http\\Controllers\\Api\\HoldController;\n"
        "\n"
        "Route::post('/holds/{id}/fulfill', [HoldController::class, 'fulfill']);\n"
        "Route::get('/holds', [HoldController::class, 'index']);\n", encoding="utf-8")
    (root / "app/Http/Controllers/Api/HoldController.php").write_text(
        "<?php\nnamespace App\\Http\\Controllers\\Api;\n"
        "use App\\Services\\HoldService;\n"
        "class HoldController {\n"
        "    public function fulfill($id) {\n"
        "        $user = auth()->user();\n"
        "        $result = HoldService::fulfillHold($user->id, $id);\n"
        "        return response()->json($result);\n"
        "    }\n"
        "    public function index() {\n"
        "        return response()->json([]);\n"
        "    }\n"
        "}\n", encoding="utf-8")
    (root / "app/Services/HoldService.php").write_text(
        "<?php\nnamespace App\\Services;\n"
        "class HoldService {\n"
        "    public static function fulfillHold($userId, $bookId) {\n"
        "        $loan = new \\App\\Models\\Loan();\n"
        "        $loan->user_id = $userId;\n"
        "        return $loan->save();\n"
        "    }\n"
        "}\n", encoding="utf-8")
    monkeypatch.setenv(rk.ENV_ROOT, str(root))
    return root


TS_DIFF = [
    "import http from '@/api/http'",
    "",
    "export async function fulfillHold(id: string) {",
    "  return http.post(`/api/holds/${id}/fulfill`)",
    "}",
]


def _api_section(block: str) -> str:
    marker = "API ROUTE CONTEXT"
    if marker not in block:
        return ""
    return block.split(marker, 1)[1]


def test_api_route_context_resolves_frontend_to_service(api_route_repo):
    block = rk.collect_repo_knowledge(
        _provider(),
        changed_paths=["frontend/src/api/holds.ts"],
        diff_text=_diff_text("frontend/src/api/holds.ts", TS_DIFF),
    )
    assert block, "expected a REPO KNOWLEDGE block"
    section = _api_section(block)
    assert section, "expected an API ROUTE CONTEXT section"
    # Full chain: frontend call -> route file -> controller -> service.
    assert "FRONTEND CALL `/api/holds/${id}/fulfill`" in section
    assert "METHOD POST" in section
    assert "routes/api.php" in section
    assert "HoldController::fulfill" in section
    assert "app/Http/Controllers/Api/HoldController.php" in section
    assert "HoldService::fulfillHold" in section
    assert "app/Services/HoldService.php" in section
    assert "fulfillHold($userId, $bookId)" in section


def test_api_route_context_absent_without_route_files(api_route_repo):
    # Remove route registrations: no backend match -> no section.
    (api_route_repo / "routes/api.php").unlink()
    block = rk.collect_repo_knowledge(
        _provider(),
        changed_paths=["frontend/src/api/holds.ts"],
        diff_text=_diff_text("frontend/src/api/holds.ts", TS_DIFF),
    )
    assert "API ROUTE CONTEXT" not in block


def test_api_route_context_skips_unmatched_path(api_route_repo):
    diff = [
        "import http from '@/api/http'",
        "",
        "export function ping() {",
        "  return http.get('/api/no-such-endpoint')",
        "}",
    ]
    block = rk.collect_repo_knowledge(
        _provider(),
        changed_paths=["frontend/src/api/ping.ts"],
        diff_text=_diff_text("frontend/src/api/ping.ts", diff),
    )
    # Route file exists but nothing matches -> section omitted silently.
    assert "API ROUTE CONTEXT" not in block


# ---------------------------------------------------------------------------
# P3.16 PROJECT CONTEXT (repo intent files)
# ---------------------------------------------------------------------------

@pytest.fixture()
def context_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "docs").mkdir(parents=True)
    (root / ".ai").mkdir(parents=True)
    (root / "AGENTS.md").write_text("# Agents\nLibrary holds expire after 14 days.\n", encoding="utf-8")
    (root / "README.md").write_text("# LibMgmt\nA library management system.\n", encoding="utf-8")
    (root / "CONTRIBUTING.md").write_text("Run pytest before submitting.\n", encoding="utf-8")
    (root / "docs/architecture.md").write_text("Holds are fulfilled by HoldService.\n", encoding="utf-8")
    (root / "docs/deep/nested.md").parent.mkdir(parents=True, exist_ok=True)
    (root / "docs/deep/nested.md").write_text("nested doc must not be ingested\n", encoding="utf-8")
    (root / ".ai/notes.md").write_text("AI-specific note.\n", encoding="utf-8")
    (root / "src/hold.py").write_text("def fulfill():\n    return 1\n", encoding="utf-8")
    monkeypatch.setenv(rk.ENV_ROOT, str(root))
    return root


@pytest.fixture()
def api_route_backend_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Monorepo layout: Laravel backend under backend/, axios frontend."""
    root = tmp_path / "repo"
    (root / "backend/routes").mkdir(parents=True)
    (root / "backend/app/Http/Controllers/Api").mkdir(parents=True)
    (root / "backend/app/Services").mkdir(parents=True)
    (root / "backend/routes/api.php").write_text(
        "<?php\n"
        "use App\\Http\\Controllers\\Api\\HoldController;\n"
        "\n"
        "Route::middleware('auth:sanctum')->group(function () {\n"
        "    Route::post('/holds/{hold}/fulfill', [HoldController::class, 'fulfill']);\n"
        "});\n"
        "Route::middleware(['auth:sanctum', 'role:admin,librarian'])->group(function () {\n"
        "    Route::get('/admin/holds', [HoldController::class, 'adminIndex']);\n"
        "    Route::put('/admin/holds/{hold}/priority', [HoldController::class, 'updatePriority']);\n"
        "});\n", encoding="utf-8")
    (root / "backend/app/Http/Controllers/Api/HoldController.php").write_text(
        "<?php\nnamespace App\\Http\\Controllers\\Api;\n"
        "use App\\Services\\HoldService;\n"
        "class HoldController {\n"
        "    public function fulfill($id) {\n"
        "        $result = HoldService::fulfillHold($user->id, $id);\n"
        "        return response()->json($result);\n"
        "    }\n"
        "    public function adminIndex() {\n"
        "        return response()->json([]);\n"
        "    }\n"
        "    public function updatePriority($id) {\n"
        "        return response()->json([]);\n"
        "    }\n"
        "}\n", encoding="utf-8")
    (root / "backend/app/Services/HoldService.php").write_text(
        "<?php\nnamespace App\\Services;\n"
        "class HoldService {\n"
        "    public static function fulfillHold($userId, $bookId) {\n"
        "        $loan = new \\App\\Models\\Loan();\n"
        "        $loan->user_id = $userId;\n"
        "        return $loan->save();\n"
        "    }\n"
        "}\n", encoding="utf-8")
    monkeypatch.setenv(rk.ENV_ROOT, str(root))
    return root


def _context_diff() -> str:
    return _diff_text("src/hold.py", ["def fulfill():", "    return compute()"])


def _context_section(block: str) -> str:
    marker = "PROJECT CONTEXT"
    if marker not in block:
        return ""
    return block.split(marker, 1)[1]


def test_project_context_injected_from_intent_files(context_repo):
    block = rk.collect_repo_knowledge(
        _provider(),
        changed_paths=["src/hold.py"],
        diff_text=_context_diff(),
    )
    assert block, "expected a REPO KNOWLEDGE block"
    section = _context_section(block)
    assert section, "expected a PROJECT CONTEXT section"
    assert "Library holds expire after 14 days." in section
    assert "A library management system." in section
    assert "Run pytest before submitting." in section
    assert "Holds are fulfilled by HoldService." in section
    assert "AI-specific note." in section
    # docs/ is one level deep only.
    assert "nested doc must not be ingested" not in section


def test_project_context_prioritizes_agents_and_readme(context_repo):
    block = rk.collect_repo_knowledge(
        _provider(),
        changed_paths=["src/hold.py"],
        diff_text=_context_diff(),
    )
    section = _context_section(block)
    assert section.index("AGENTS.md") < section.index("README.md")
    assert section.index("README.md") < section.index("docs/architecture.md")


def test_project_context_disabled_by_setting(context_repo, monkeypatch: pytest.MonkeyPatch):
    fake = types.SimpleNamespace(pr_reviewer={
        "repo_context_enabled": True,
        "repo_context_files_enabled": False,
    })
    monkeypatch.setattr(rk, "get_settings", lambda: fake)
    block = rk.collect_repo_knowledge(
        _provider(),
        changed_paths=["src/hold.py"],
        diff_text=_context_diff(),
    )
    assert "PROJECT CONTEXT" not in block


def test_project_context_respects_max_chars(context_repo, monkeypatch: pytest.MonkeyPatch):
    fake = types.SimpleNamespace(pr_reviewer={
        "repo_context_enabled": True,
        "repo_context_files_max_chars": 200,
    })
    monkeypatch.setattr(rk, "get_settings", lambda: fake)
    block = rk.collect_repo_knowledge(
        _provider(),
        changed_paths=["src/hold.py"],
        diff_text=_context_diff(),
    )
    section = _context_section(block)
    assert section
    # Budget covers file excerpts only; the section stays small.
    assert len(section) < 600


def test_project_context_absent_without_intent_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "src/hold.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.setenv(rk.ENV_ROOT, str(root))
    block = rk.collect_repo_knowledge(
        _provider(),
        changed_paths=["src/hold.py"],
        diff_text=_context_diff(),
    )
    assert "PROJECT CONTEXT" not in block


TS_GENERIC_DIFF = [
    "export async function fulfillHold(id: number | string): Promise<HoldDetailResponse> {",
    "  const { data } = await http.post<HoldDetailResponse>(`/holds/${id}/fulfill`, {});",
    "  return data;",
    "}",
    "export async function listAdminHolds() {",
    "  const { data } = await http.get<{ data: { holds: Hold[] }; meta: HoldListMeta }>(",
    "    '/admin/holds',",
    "    { params },",
    "  );",
    "  return { data: data.data.holds, meta: data.meta };",
    "}",
]


def test_api_route_context_ts_generics_nested_backend(api_route_backend_repo):
    """P3.14: `http.get<T>(...)` call sites + backend/routes/*.php registrations."""
    block = rk.collect_repo_knowledge(
        _provider(),
        changed_paths=["frontend/src/api/holds.ts"],
        diff_text=_diff_text("frontend/src/api/holds.ts", TS_GENERIC_DIFF),
    )
    assert block, "expected a REPO KNOWLEDGE block"
    section = _api_section(block)
    assert section, "expected an API ROUTE CONTEXT section"
    assert "FRONTEND CALL `/holds/${id}/fulfill` (METHOD POST)" in section
    assert "backend/routes/api.php" in section
    assert "HoldController::fulfill" in section
    assert "backend/app/Http/Controllers/Api/HoldController.php" in section
    assert "HoldService::fulfillHold" in section
    assert "backend/app/Services/HoldService.php" in section
    # Generic-typed GET with a multiline argument list also resolves.
    assert "FRONTEND CALL `/admin/holds` (METHOD GET)" in section
    assert "HoldController::adminIndex" in section


def test_api_route_context_disabled_by_setting(api_route_backend_repo, monkeypatch):
    monkeypatch.setattr(
        rk, "get_settings",
        lambda: types.SimpleNamespace(
            pr_reviewer={"repo_context_enabled": True,
                         "repo_context_api_route_enabled": False}))
    block = rk.collect_repo_knowledge(
        _provider(),
        changed_paths=["frontend/src/api/holds.ts"],
        diff_text=_diff_text("frontend/src/api/holds.ts", TS_GENERIC_DIFF),
    )
    assert "API ROUTE CONTEXT" not in block


# ---------------------------------------------------------------------------
# P3.13 depth-2 callee expansion
# ---------------------------------------------------------------------------

@pytest.fixture()
def depth2_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "repo"
    (root / "app/Services").mkdir(parents=True)
    (root / "app/Services/HoldService.php").write_text(
        "<?php\nnamespace App\\Services;\n"
        "class HoldService {\n"
        "    public static function fulfillHold($userId, $bookId) {\n"
        "        return LoanLedger::post($userId, $bookId);\n"
        "    }\n"
        "}\n", encoding="utf-8")
    (root / "app/Services/LoanLedger.php").write_text(
        "<?php\nnamespace App\\Services;\n"
        "class LoanLedger {\n"
        "    public static function post($userId, $bookId) {\n"
        "        $loan = new \\App\\Models\\Loan();\n"
        "        $loan->user_id = $userId;\n"
        "        return $loan->save();\n"
        "    }\n"
        "}\n", encoding="utf-8")
    monkeypatch.setenv(rk.ENV_ROOT, str(root))
    return root


DEPTH2_DIFF = [
    "<?php",
    "namespace App\\Controllers\\Api;",
    "",
    "use App\\Services\\HoldService;",
    "",
    "class HoldController {",
    "    public function create() {",
    "        $hold = HoldService::fulfillHold($user->id, $bookId);",
    "    }",
    "}",
]


def test_callee_context_depth2_expansion(depth2_repo):
    block = rk.collect_repo_knowledge(
        _provider(),
        changed_paths=["app/Controllers/Api/HoldController.php"],
        diff_text=_diff_text("app/Controllers/Api/HoldController.php", DEPTH2_DIFF),
    )
    assert block, "expected a REPO KNOWLEDGE block"
    section = _callee_section(block)
    assert section, "expected a CALLEE CONTEXT section"
    # Depth-1: the directly referenced callee.
    assert "HoldService::fulfillHold" in section
    assert "app/Services/HoldService.php" in section
    # Depth-2: the call inside the injected excerpt resolves too.
    assert "LoanLedger::post" in section
    assert "app/Services/LoanLedger.php" in section
    assert "depth-2 via `HoldService::fulfillHold`" in section
    assert "post($userId, $bookId)" in section


def test_callee_context_depth2_disabled(depth2_repo, monkeypatch):
    monkeypatch.setattr(
        rk, "get_settings",
        lambda: types.SimpleNamespace(
            pr_reviewer={"repo_context_enabled": True,
                         "repo_context_callee_depth_2": False}))
    block = rk.collect_repo_knowledge(
        _provider(),
        changed_paths=["app/Controllers/Api/HoldController.php"],
        diff_text=_diff_text("app/Controllers/Api/HoldController.php", DEPTH2_DIFF),
    )
    section = _callee_section(block)
    assert section, "expected a CALLEE CONTEXT section"
    assert "HoldService::fulfillHold" in section
    # The depth-1 excerpt still mentions the call textually, but no depth-2
    # block is emitted for it.
    assert "app/Services/LoanLedger.php" not in section
    assert "depth-2 via" not in section


# ---------------------------------------------------------------------------
# PROJECT CONTEXT cache (repo-static section only)
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _clear_project_context_cache():
    rk._project_context_cache._entries.clear()
    yield
    rk._project_context_cache._entries.clear()


def _count_fs_reads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    reads: list[str] = []
    orig_read = rk._FsBackend.read

    def counting_read(self, path, max_bytes=rk.MAX_FILE_BYTES):
        reads.append(path)
        return orig_read(self, path, max_bytes)

    monkeypatch.setattr(rk._FsBackend, "read", counting_read)
    return reads


def _collect_context_block(provider=None):
    return rk.collect_repo_knowledge(
        provider if provider is not None else _provider(),
        changed_paths=["src/hold.py"],
        diff_text=_context_diff(),
    )


def test_project_context_cached_across_calls(context_repo, monkeypatch):
    reads = _count_fs_reads(monkeypatch)
    block1 = _collect_context_block()
    block2 = _collect_context_block()
    assert "Library holds expire after 14 days." in block1
    assert _context_section(block1) == _context_section(block2)
    # Second build reused the cached section: intent files were stat'ed, not re-read.
    assert reads.count("AGENTS.md") == 1
    assert reads.count("README.md") == 1


def test_project_context_cache_invalidated_on_content_change(context_repo, monkeypatch):
    reads = _count_fs_reads(monkeypatch)
    _collect_context_block()
    (context_repo / "AGENTS.md").write_text(
        "# Agents\nHolds now expire after 30 days.\n", encoding="utf-8")
    block = _collect_context_block()
    section = _context_section(block)
    assert "expire after 30 days" in section
    assert "expire after 14 days" not in section
    assert reads.count("AGENTS.md") == 2


def test_project_context_cache_invalidated_on_new_file(context_repo, monkeypatch):
    reads = _count_fs_reads(monkeypatch)
    _collect_context_block()
    (context_repo / "README-extra.md").write_text(
        "Extra readme notes.\n", encoding="utf-8")
    block = _collect_context_block()
    assert "Extra readme notes." in _context_section(block)
    assert reads.count("AGENTS.md") == 2


def test_project_context_cache_ttl_expiry_rebuilds(context_repo, monkeypatch):
    reads = _count_fs_reads(monkeypatch)
    _collect_context_block()
    # Force every cached entry past its expiry.
    for key in list(rk._project_context_cache._entries):
        value, _expires = rk._project_context_cache._entries[key]
        rk._project_context_cache._entries[key] = (value, 0)
    _collect_context_block()
    assert reads.count("AGENTS.md") == 2


def test_project_context_cache_never_hides_diff_sections(context_repo, monkeypatch):
    reads = _count_fs_reads(monkeypatch)
    diff_missing = _diff_text(
        "src/hold.py", ["def fulfill():", "    return 1", "from ghost.module import thing"])
    block_missing = rk.collect_repo_knowledge(
        _provider(), changed_paths=["src/hold.py"], diff_text=diff_missing)
    block_clean = _collect_context_block()
    assert "ghost/module.py" in block_missing
    assert "ghost/module.py" not in block_clean
    # The repo-static section was served from cache on the second call while the
    # diff-relevant MISSING FILES section was recomputed per diff.
    tail = "### `.ai/notes.md`\nAI-specific note."
    project_missing = block_missing.split("PROJECT CONTEXT", 1)[1].split(tail, 1)[0]
    project_clean = block_clean.split("PROJECT CONTEXT", 1)[1].split(tail, 1)[0]
    assert project_missing == project_clean
    assert reads.count("AGENTS.md") == 1


def test_project_context_cache_disabled_setting(context_repo, monkeypatch):
    fake = types.SimpleNamespace(pr_reviewer={
        "repo_context_enabled": True,
        "repo_context_files_enabled": False,
    })
    monkeypatch.setattr(rk, "get_settings", lambda: fake)
    reads = _count_fs_reads(monkeypatch)
    block = _collect_context_block()
    assert "PROJECT CONTEXT" not in block
    assert "AGENTS.md" not in reads
    assert not rk._project_context_cache._entries
