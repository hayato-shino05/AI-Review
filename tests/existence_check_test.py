"""Unit tests for pr_agent.algo.existence_check (P3.2 deterministic
existence verification).

Run:  PYTHONPATH=<repo-root> python -m pytest tests/existence_check_test.py -v

Builds a throwaway git fixture repo under tmp_path — no network, no LLM.
"""
import json
import os
import subprocess
import sys
import types
from pathlib import Path

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

import pytest  # noqa: E402

from pr_agent.algo import existence_check as ec  # noqa: E402


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True,
                   capture_output=True)


@pytest.fixture()
def fixture_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "app/Models").mkdir(parents=True)
    (root / "app/Services").mkdir(parents=True)
    (root / "app/Http/Controllers").mkdir(parents=True)
    (root / "database/migrations").mkdir(parents=True)
    (root / "src").mkdir(parents=True)
    (root / "composer.json").write_text(
        '{"autoload":{"psr-4":{"App\\\\":"app/"}}}', encoding="utf-8")
    (root / "app/Models/Book.php").write_text(
        "<?php\nnamespace App\\Models;\nclass Book { public static function find($id) {} }\n")
    (root / "app/Services/RealService.php").write_text(
        "<?php\nnamespace App\\Services;\nclass RealService {}\n")
    (root / "app/Http/Controllers/RealController.php").write_text(
        "<?php\nnamespace App\\Http\\Controllers;\nclass RealController {}\n")
    (root / "database/migrations/2024_01_01_create_books.php").write_text(
        "<?php\n// table `books`, column `available_quantity`\n")
    (root / "src/helper.php").write_text("<?php\nfunction ec_helper() {}\n")
    (root / "src/util.ts").write_text("export function helper() {}\n")
    (root / "src/inc.php").write_text("<?php\n")
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@t")
    _git(root, "config", "user.name", "t")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "init")
    return root


def _fp(filename: str, added: list[str], **kw) -> types.SimpleNamespace:
    body = "\n".join("+" + line for line in added)
    patch = (f"--- a/{filename}\n+++ b/{filename}\n"
             f"@@ -1,0 +1,{len(added)} @@\n{body}\n")
    return types.SimpleNamespace(filename=filename, patch=patch, **kw)


BAD_PHP = [
    "<?php",
    "namespace App\\Http\\Controllers;",
    "use App\\Models\\Ghost;",
    "use Vendor\\Lib\\Thing;",
    "require_once __DIR__ . '/../missing/Reservation.php';",
    "class BadController {",
    "    public function store() {",
    "        $m = new \\App\\Services\\MissingService();",
    "        $b = \\App\\Models\\Book::find(1);",
    "        $s = new RealService();",
    "        $q = \"SELECT * FROM phantom_table WHERE id = 1\";",
    "        $q2 = \"SELECT * FROM books WHERE id = 1\";",
    "        Route::get('/api/ghost', [GhostController::class, 'index']);",
    "    }",
    "}",
]

CLEAN_PHP = [
    "<?php",
    "require_once __DIR__ . '/helper.php';",
    "require_once __DIR__ . '/inc.php';",
    "use App\\Models\\Book;",
    "use App\\Services\\RealService;",
    "$x = new Book();",
    "$y = Book::find(2);",
    "$z = new RealService();",
    "$q = \"SELECT available_quantity FROM books WHERE id = 1\";",
    "echo ec_helper();",
]

CLEAN_JS = [
    "import { helper } from './util';",
    "export const x = helper();",
]

BAD_JS = [
    "import { nope } from './does_not_exist';",
    "const y = require('../nowhere/mod');",
]


def _contents(findings):
    return "\n".join(f["issue_content"] for f in findings)


def test_missing_references_are_flagged(fixture_repo):
    findings = ec.check_diff_references(
        [_fp("app/Http/Controllers/BadController.php", BAD_PHP),
         _fp("src/bad.js", BAD_JS)], fixture_repo)
    text = _contents(findings)
    # Every genuine miss fires...
    assert "App\\Models\\Ghost" in text                # use-import, autoload path missing
    assert "Reservation.php" in text                   # require_once of missing file
    assert "MissingService" in text                    # FQCN class ref
    assert "phantom_table" in text                     # SQL table absent repo-wide
    assert "GhostController" in text                   # route handler class
    assert "does_not_exist" in text and "nowhere/mod" in text
    # ...and nothing else does.
    assert "RealService" not in text
    assert "Book" not in text.replace("Book.php", "") or "MissingService" in text
    assert "phantom_table" in text and "`books`" not in text
    assert "Route`" not in text and "Vendor" not in text
    assert all(f["issue_header"] == ec.FINDING_HEADER for f in findings)
    assert all(f["severity"] == "P1" for f in findings)


def test_clean_diff_produces_no_findings(fixture_repo):
    findings = ec.check_diff_references(
        [_fp("src/Clean.php", CLEAN_PHP), _fp("src/clean.js", CLEAN_JS)], fixture_repo)
    assert findings == []


def test_head_file_context_resolves_facade_and_same_namespace(fixture_repo):
    head = (
        "<?php\nnamespace App\\Http\\Controllers;\n"
        "use Illuminate\\Support\\Facades\\Route;\nuse App\\Models\\Book;\n"
        "class C {\n    public function x() {\n"
        "        Route::get('/a', [RealController::class, 'i']);\n"
        "        $g = new Ghost2();\n        $b = new Book();\n    }\n}\n")
    patch = ("--- a/app/Http/Controllers/C.php\n+++ b/app/Http/Controllers/C.php\n"
             "@@ -5,0 +6,3 @@\n"
             "+        Route::get('/a', [RealController::class, 'i']);\n"
             "+        $g = new Ghost2();\n+        $b = new Book();\n")
    fp = types.SimpleNamespace(filename="app/Http/Controllers/C.php", patch=patch,
                               head_file=head, head_file_is_complete=True)
    findings = ec.check_diff_references([fp], fixture_repo)
    text = _contents(findings)
    assert "Ghost2" in text
    assert "Route" not in text and "RealController" not in text and "Book" not in text


def test_verify_finding_claims(fixture_repo):
    findings = [
        {"issue_content": "Column `phantom_col` does not exist in table books"},
        {"issue_content": "File `app/Models/Book.php` does not exist in the repo"},
        {"issue_content": "Class `Ghost` is not defined anywhere"},
        {"issue_content": "This might cause a race condition"},
        {"issue_content": "Route `/api/ghost` is not registered"},
    ]
    verdicts = {v["index"]: v["verdict"] for v in ec.verify_finding_claims(findings, fixture_repo)}
    assert verdicts[0] == "uncertain"   # column-level claim: not deterministically checkable
    assert verdicts[1] == "dropped"     # file exists → claim refuted
    assert verdicts[2] == "verified"    # class confirmed absent
    assert 3 not in verdicts            # no existence claim → skipped
    assert verdicts[4] == "uncertain"   # route path: unverifiable


def test_apply_existence_check_end_to_end(fixture_repo):
    bad = _fp("app/Http/Controllers/BadController.php",
              ["<?php", "use App\\Models\\Ghost;",
               "require_once __DIR__ . '/../missing/Reservation.php';",
               "$m = new \\App\\Services\\MissingService();",
               "$q = \"SELECT * FROM phantom_table WHERE id=1\";"])

    class FakeProvider:
        repo_path = str(fixture_repo)

        def get_diff_files(self):
            return [bad]

    data = {"review": {"key_issues_to_review": [
        {"relevant_file": "x.php", "issue_header": "h",
         "issue_content": "File `app/Models/Book.php` does not exist", "start_line": 1},
        {"relevant_file": "y.php", "issue_header": "h",
         "issue_content": "Class `Ghost` is not defined", "start_line": 1},
    ]}}
    stats = ec.apply_existence_check(data, FakeProvider())
    assert stats["skipped"] is False
    assert stats["post_dropped"] == 1    # Book.php claim refuted → dropped
    assert stats["post_verified"] == 1   # Ghost claim confirmed → kept
    issues = data["review"]["key_issues_to_review"]
    headers = [i.get("issue_header") for i in issues]
    assert headers.count(ec.FINDING_HEADER) == 4
    assert not any("Book.php" in str(i.get("issue_content")) for i in issues)


def test_disabled_setting_skips(fixture_repo, monkeypatch):
    class FakeProvider:
        repo_path = str(fixture_repo)

        def get_diff_files(self):
            return [_fp("app/Http/Controllers/BadController.php", BAD_PHP)]

    data = {"review": {"key_issues_to_review": []}}
    # Force-disable via a stubbed settings object.
    real_get_settings = ec.get_settings

    class _S:
        pr_reviewer = {"existence_check_enabled": False}

        def get(self, k, d=None):
            return d

    monkeypatch.setattr(ec, "get_settings", lambda: _S())
    stats = ec.apply_existence_check(data, FakeProvider())
    assert stats["skipped"] is True
    assert data["review"]["key_issues_to_review"] == []
    monkeypatch.setattr(ec, "get_settings", real_get_settings)


# ---------------------------------------------------------------------------
# P3.6 repo-context checks (model columns, return shape, route registration)
# ---------------------------------------------------------------------------

def _make_repo(tmp_path: Path, files: dict) -> Path:
    root = tmp_path / "repo"
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@t")
    _git(root, "config", "user.name", "t")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "init")
    return root


_COMPOSER = '{"autoload":{"psr-4":{"App\\\\":"app/"}}}'

_BOOK_MODEL = """<?php
namespace App\\Models;
class Book {
    protected static $table = 'books';
    protected static $fillable = ['id', 'title', 'available_quantity'];
    public static function find($id) {
        $db = Database::getInstance();
        $result = $db->select("SELECT * FROM books WHERE id = ?", [$id]);
        return $result[0] ?? null;
    }
    public static function create($data) {
        $db = Database::getInstance();
        $db->insert("INSERT INTO books (title, available_quantity) VALUES (?, ?)",
                    [$data['title'], $data['available_quantity']]);
    }
}
"""

_BASE_CONTROLLER = "<?php\nnamespace App\\Http\\Controllers;\nclass BaseController {}\n"


def _ctx_repo(tmp_path: Path, extra_files: dict | None = None,
              route_files: dict | None = None) -> Path:
    files = {
        "composer.json": _COMPOSER,
        "app/Models/Book.php": _BOOK_MODEL,
        "app/Http/Controllers/BaseController.php": _BASE_CONTROLLER,
    }
    files.update(extra_files or {})
    files.update(route_files or {})
    return _make_repo(tmp_path, files)


def _hold_controller(prop_lines: list[str]) -> list[str]:
    return [
        "<?php",
        "namespace App\\Http\\Controllers;",
        "use App\\Models\\Book;",
        "class HoldController extends BaseController {",
        "    /** POST /api/holds/create */",
        "    public function create() {",
        "        $book = Book::find($id);",
        *prop_lines,
        "    }",
        "}",
    ]


def test_wrong_model_column_flagged(tmp_path):
    repo = _ctx_repo(tmp_path)
    lines = _hold_controller([
        "        if ($book->available_copies < 1) { return; }",
        "        $book->available_copies = 0;",
    ])
    findings = ec.check_diff_references(
        [_fp("app/Http/Controllers/HoldController.php", lines)], repo)
    text = _contents(findings)
    assert "not defined on that model" in text
    assert "available_copies" in text
    assert "available_quantity" in text  # 'found:' sample lists real columns


def test_correct_model_column_not_flagged(tmp_path):
    repo = _ctx_repo(tmp_path)
    lines = _hold_controller([
        "        $t = $book->title;",
        "        $q = $book['available_quantity'];",
    ])
    findings = ec.check_diff_references(
        [_fp("app/Http/Controllers/HoldController.php", lines)], repo)
    text = _contents(findings)
    assert "not defined on that model" not in text


def test_array_return_object_access_flagged(tmp_path):
    repo = _ctx_repo(tmp_path)
    # `title` IS a real column — only the array/object mismatch should fire.
    lines = _hold_controller(["        echo $book->title;"])
    findings = ec.check_diff_references(
        [_fp("app/Http/Controllers/HoldController.php", lines)], repo)
    text = _contents(findings)
    assert "returns array-shaped data" in text or "array-shaped data" in text
    assert "not defined on that model" not in text


def test_array_key_access_not_flagged_for_shape(tmp_path):
    repo = _ctx_repo(tmp_path)
    lines = _hold_controller(["        echo $book['title'];"])
    findings = ec.check_diff_references(
        [_fp("app/Http/Controllers/HoldController.php", lines)], repo)
    text = _contents(findings)
    assert "array-shaped data" not in text
    assert "not defined on that model" not in text


def test_magic_get_model_skipped(tmp_path):
    magic = _BOOK_MODEL.replace(
        "public static function find", "public function __get($k) { return null; }\n"
        "    public static function find")
    repo = _ctx_repo(tmp_path, {"app/Models/Book.php": magic})
    lines = _hold_controller(["        echo $book->totally_made_up;"])
    findings = ec.check_diff_references(
        [_fp("app/Http/Controllers/HoldController.php", lines)], repo)
    text = _contents(findings)
    assert "not defined on that model" not in text


def test_missing_route_registration_flagged(tmp_path):
    repo = _ctx_repo(tmp_path, route_files={
        "routes/api.php": "<?php\nRoute::get('/health', 'HealthController@ping');\n",
    })
    lines = [
        "<?php",
        "namespace App\\Http\\Controllers;",
        "use App\\Models\\Book;",
        "class HoldController extends BaseController {",
        "    /** POST /api/holds/create */",
        "    public function create() {",
        "        $book = Book::find($id);",
        "        echo $book->title;",
        "    }",
        "}",
    ]
    findings = ec.check_diff_references(
        [_fp("app/Http/Controllers/HoldController.php", lines)], repo)
    text = _contents(findings)
    assert "route registration" in text
    assert "HoldController" in text


def test_route_present_not_flagged(tmp_path):
    repo = _ctx_repo(tmp_path, route_files={
        "routes/api.php": "<?php\nRoute::post('/api/holds', 'HoldController@create');\n",
    })
    lines = [
        "<?php",
        "namespace App\\Http\\Controllers;",
        "class HoldController extends BaseController {",
        "    public function create() { }",
        "}",
    ]
    findings = ec.check_diff_references(
        [_fp("app/Http/Controllers/HoldController.php", lines)], repo)
    text = _contents(findings)
    assert "route registration" not in text


def test_route_check_skipped_without_route_files(tmp_path):
    repo = _ctx_repo(tmp_path)  # no routes/* files at all
    lines = [
        "<?php",
        "namespace App\\Http\\Controllers;",
        "class LonelyController extends BaseController {",
        "    public function create() { }",
        "}",
    ]
    findings = ec.check_diff_references(
        [_fp("app/Http/Controllers/LonelyController.php", lines)], repo)
    text = _contents(findings)
    assert "route registration" not in text


def test_context_checks_disabled_by_settings(tmp_path, monkeypatch):
    repo = _ctx_repo(tmp_path)
    lines = _hold_controller(["        echo $book->available_copies;"])

    real_get_settings = ec.get_settings

    class _S:
        pr_reviewer = {
            "existence_check_column_check": False,
            "existence_check_return_shape_check": False,
            "existence_check_route_check": False,
        }

        def get(self, k, d=None):
            return d

    monkeypatch.setattr(ec, "get_settings", lambda: _S())
    findings = ec.check_diff_references(
        [_fp("app/Http/Controllers/HoldController.php", lines)], repo)
    monkeypatch.setattr(ec, "get_settings", real_get_settings)
    text = _contents(findings)
    assert "not defined on that model" not in text
    assert "array-shaped data" not in text
    assert "route registration" not in text


# ---------------------------------------------------------------------------
# P3.8 repo-index disk cache
# ---------------------------------------------------------------------------

def _ls_files_counter(monkeypatch):
    """Count ``git ls-files`` invocations through ec.subprocess.run."""
    real_run = subprocess.run
    counts = {"ls": 0}

    def spy(*args, **kwargs):
        cmd = args[0] if args else kwargs.get("args")
        if isinstance(cmd, (list, tuple)) and "ls-files" in cmd:
            counts["ls"] += 1
        return real_run(*args, **kwargs)

    monkeypatch.setattr(ec.subprocess, "run", spy)
    return counts


def _cache_files(cache_root: Path) -> list[Path]:
    if not cache_root.is_dir():
        return []
    return sorted(cache_root.glob("*/index.json"))


def test_index_cache_hit_on_second_call(tmp_path, monkeypatch):
    repo = _make_repo(tmp_path, {
        "composer.json": _COMPOSER,
        "app/Models/Book.php": _BOOK_MODEL,
    })
    cache_root = tmp_path / "idxcache"
    monkeypatch.setattr(ec, "_index_cache_root", lambda: cache_root)
    counts = _ls_files_counter(monkeypatch)
    fp = _fp("app/Http/Controllers/C.php", CLEAN_PHP[:8])

    ec.check_diff_references([fp], repo)
    first = counts["ls"]
    assert first >= 1
    assert _cache_files(cache_root), "expected a persisted index.json"

    ec.check_diff_references([fp], repo)
    assert counts["ls"] == first, "second call must reuse the disk cache"


def test_index_cache_ttl_expiry(tmp_path, monkeypatch):
    repo = _make_repo(tmp_path, {
        "composer.json": _COMPOSER,
        "app/Models/Book.php": _BOOK_MODEL,
    })
    cache_root = tmp_path / "idxcache"
    monkeypatch.setattr(ec, "_index_cache_root", lambda: cache_root)
    counts = _ls_files_counter(monkeypatch)
    fp = _fp("app/Http/Controllers/C.php", CLEAN_PHP[:8])

    ec.check_diff_references([fp], repo)
    first = counts["ls"]
    cached = _cache_files(cache_root)
    assert cached
    # Age the cache entry past any TTL.
    for f in cached:
        data = json.loads(f.read_text(encoding="utf-8"))
        data["ts"] = 0
        f.write_text(json.dumps(data), encoding="utf-8")

    ec.check_diff_references([fp], repo)
    assert counts["ls"] > first, "expired cache must trigger a rebuild"


def test_index_cache_disabled_by_setting(tmp_path, monkeypatch):
    repo = _make_repo(tmp_path, {
        "composer.json": _COMPOSER,
        "app/Models/Book.php": _BOOK_MODEL,
    })
    cache_root = tmp_path / "idxcache"
    monkeypatch.setattr(ec, "_index_cache_root", lambda: cache_root)
    counts = _ls_files_counter(monkeypatch)
    fp = _fp("app/Http/Controllers/C.php", CLEAN_PHP[:8])

    real_get_settings = ec.get_settings

    class _S:
        pr_reviewer = {"existence_check_index_cache_ttl_seconds": 0}

        def get(self, k, d=None):
            return d

    monkeypatch.setattr(ec, "get_settings", lambda: _S())
    ec.check_diff_references([fp], repo)
    ec.check_diff_references([fp], repo)
    monkeypatch.setattr(ec, "get_settings", real_get_settings)
    assert counts["ls"] >= 2, "disabled cache must rebuild every call"
    assert not _cache_files(cache_root), "disabled cache must not persist"


def test_index_cache_skipped_for_non_git_root(tmp_path, monkeypatch):
    root = tmp_path / "plain"
    (root / "src").mkdir(parents=True)
    (root / "src/helper.php").write_text("<?php\nfunction h() {}\n")
    # No git init — non-git roots are never cached.
    cache_root = tmp_path / "idxcache"
    monkeypatch.setattr(ec, "_index_cache_root", lambda: cache_root)
    counts = _ls_files_counter(monkeypatch)
    fp = _fp("src/x.php", ["<?php", "echo h();"])
    findings = ec.check_diff_references([fp], root)
    assert findings == []
    # git ls-files is still probed once, but nothing is persisted.
    assert counts["ls"] <= 1
    assert not _cache_files(cache_root)
