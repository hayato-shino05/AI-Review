"""Deterministic label suggestions for the ``/labels`` slash command.

Maps PR title/body keywords and changed file paths/extensions to a small set
of conventional labels. Pure functions only — no LLM, no I/O — so the command
works on the free tier and is fully testable.
"""

MAX_LABELS = 5
_TEXT_MAX_CHARS = 2000
_PATHS_MAX = 500

# (label, keywords). Title hits are considered before body/commit hits;
# evaluation order decides priority within each group.
_KEYWORD_RULES = [
    ("bug", ("fix", "fixes", "fixed", "bug", "bugfix", "hotfix",
             "regression", "broken", "crash")),
    ("feature", ("feat", "feature", "add", "implement", "support")),
    ("security", ("security", "vulnerability", "cve", "auth", "permission")),
    ("performance", ("perf", "performance", "optimize", "speed", "latency")),
    ("refactoring", ("refactor", "cleanup", "restructure")),
    ("documentation", ("doc", "docs", "documentation", "readme")),
    ("tests", ("test", "tests", "testing", "coverage")),
    ("dependencies", ("dependenc", "deps", "bump", "upgrade", "chore")),
    ("ci", ("ci", "pipeline", "workflow")),
    ("database", ("migration", "schema", "database", "sql")),
    ("infrastructure", ("infra", "deploy", "deployment", "docker",
                        "kubernetes", "helm")),
]

# (label, rule). A rule matches when any changed path has a listed prefix, an
# exact basename, an extension substring, or a basename substring.
_PATH_RULES = [
    ("documentation", {
        "prefixes": ("docs/", "doc/", "documentation/"),
        "names": ("readme", "changelog", "license", "contributing",
                  "code_of_conduct"),
        "extensions": (".md", ".rst", ".adoc"),
        "name_patterns": (),
    }),
    ("tests", {
        "prefixes": ("tests/", "test/", "testing/", "__tests__/", "e2e/",
                     "spec/"),
        "names": (),
        "extensions": (".test.", ".spec."),
        "name_patterns": ("test_", "_test.", ".test.", ".spec."),
    }),
    ("database", {
        "prefixes": ("migrations/", "migration/", "db/migrate/", "alembic/",
                     "prisma/migrations/"),
        "names": (),
        "extensions": (),
        "name_patterns": ("migration", "schema."),
    }),
    ("infrastructure", {
        "prefixes": ("deploy/", "deployment/", "infra/", "infrastructure/",
                     "terraform/", "k8s/", "kubernetes/", "helm/",
                     ".github/workflows/"),
        "names": ("dockerfile", "docker-compose.yml", "docker-compose.yaml",
                  "makefile"),
        "extensions": (),
        "name_patterns": (),
    }),
    ("dependencies", {
        "prefixes": (),
        "names": ("package.json", "package-lock.json", "yarn.lock",
                  "pnpm-lock.yaml", "poetry.lock", "requirements.txt",
                  "requirements-dev.txt", "go.mod", "go.sum", "cargo.toml",
                  "cargo.lock", "gemfile", "gemfile.lock", "pom.xml",
                  "build.gradle", "build.gradle.kts"),
        "extensions": (),
        "name_patterns": (),
    }),
    ("backend", {
        "prefixes": ("src/api/", "api/", "server/", "backend/", "services/"),
        "names": (),
        "extensions": (".py", ".go", ".rb", ".java", ".kt", ".php", ".rs"),
        "name_patterns": (),
    }),
    ("frontend", {
        "prefixes": ("src/ui/", "ui/", "frontend/", "web/", "client/",
                     "components/", "pages/", "app/"),
        "names": (),
        "extensions": (".tsx", ".jsx", ".vue", ".svelte", ".css", ".scss",
                       ".less"),
        "name_patterns": (),
    }),
]


def _norm(text) -> str:
    return " ".join(str(text or "").lower().split())


def _keyword_hit(haystack: str, keyword: str) -> bool:
    """Whole-word match: ``haystack`` must be space-padded on both ends."""
    kw = keyword.strip()
    return bool(kw) and f" {kw} " in haystack


def _keyword_labels(text: str) -> list[str]:
    """Labels implied by keywords in a title/body/commit blob."""
    haystack = f" {_norm(text)[:_TEXT_MAX_CHARS]} "
    return [label for label, keywords in _KEYWORD_RULES
            if any(_keyword_hit(haystack, kw) for kw in keywords)]


def _path_labels(file_paths) -> list[str]:
    """Labels implied by changed file paths, in rule order."""
    paths = [str(p).lower() for p in (file_paths or [])[:_PATHS_MAX]]
    if not paths:
        return []
    labels = []
    for label, rule in _PATH_RULES:
        for path in paths:
            base = path.rsplit("/", 1)[-1]
            if (any(path.startswith(prefix) for prefix in rule["prefixes"])
                    or base in rule["names"] or path in rule["names"]
                    or any(ext in base for ext in rule["extensions"])
                    or any(pat in base for pat in rule["name_patterns"])):
                labels.append(label)
                break
    return labels


def suggest_labels(title: str = "", body: str = "", file_paths=None,
                   commit_messages: str = "") -> list[str]:
    """Return up to ``MAX_LABELS`` deterministic suggestions for a PR.

    Title keywords are considered first, then body keywords, commit-message
    keywords, and finally changed-file path rules. Duplicates are dropped
    preserving order. May return an empty list when nothing matches.
    """
    labels: list[str] = []

    def _add(label: str) -> None:
        if label not in labels and len(labels) < MAX_LABELS:
            labels.append(label)

    for source in (title, body, commit_messages):
        for label in _keyword_labels(source):
            _add(label)
        if len(labels) >= MAX_LABELS:
            break

    for label in _path_labels(file_paths):
        _add(label)

    return labels[:MAX_LABELS]


def format_labels_comment(labels: list[str]) -> str:
    """Render the ``/labels`` PR comment."""
    lines = ["**Suggested labels**", ""]
    if labels:
        lines.extend(f"- `{label}`" for label in labels)
        lines.append("")
        lines.append("Apply them manually if they fit — this command only "
                     "suggests, it does not modify labels.")
    else:
        lines.append("No confident label suggestions for this PR.")
    return "\n".join(lines)
