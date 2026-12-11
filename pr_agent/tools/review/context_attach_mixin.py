"""Context-feed attach methods merged into ``self.vars`` concurrently,
plus quality-gate evaluation and PR-size helpers."""

import asyncio
import re
import threading

from pr_agent.algo import repo_review_config
from pr_agent.algo.quality_gate import (
    evaluate_gate,
    gate_enabled,
    resolve_conditions,
    should_skip_small,
)
from pr_agent.tools.review.ac_traceability import (
    _AC_TRACE_MAX_ITEMS,
    _ac_traceability_markdown,
)
from pr_agent.tools.review.prompt_context import (
    _DIR_INSTRUCTIONS_SECTION_RE,
    _REPO_INSTRUCTIONS_SECTION_RE,
    _dir_instructions_block,
    _repo_instructions_block,
)
from pr_agent.tools.review.status_helpers import _as_bool
from pr_agent.tools.review.verification_mixin import _static_triage


def _pr():
    """Root pr_reviewer namespace: patched symbols resolve at call time."""
    from pr_agent.tools import pr_reviewer as _ns

    return _ns


# Shino context enrichment (safe, never breaks the review flow)
try:
    from pr_agent.algo.shino_context_enricher import (
        collect_path_based_rules,
        fetch_linked_issues_context,
        fetch_linked_issue_ac_items,
        extract_developer_suppressions,
    )
except Exception:  # shino module may not be importable in some environments
    collect_path_based_rules = None  # type: ignore[assignment]
    fetch_linked_issues_context = None  # type: ignore[assignment]
    fetch_linked_issue_ac_items = None  # type: ignore[assignment]
    extract_developer_suppressions = None  # type: ignore[assignment]


class ContextAttachMixin:
    def _ac_traceability_section(self, data) -> str:
        """Build the '## Acceptance Criteria Traceability' footer (P2-10).

        Gated by ``pr_reviewer.ac_traceability_enabled`` (default off). Uses the
        AC items cached by ``_attach_shino_context`` (lazy-fetching only when
        that step never ran), the PR's changed file paths, and the finalized
        ``key_issues_to_review`` findings. Fails open — any error returns "".
        """
        try:
            if not _as_bool(self._pr_cfg.get("ac_traceability_enabled", False)):
                return ""
            items = getattr(self, "_ac_traceability_items", None)
            if items is None and fetch_linked_issue_ac_items is not None:
                try:
                    pr = getattr(self.git_provider, "pr", None)
                    items = fetch_linked_issue_ac_items(
                        self.git_provider,
                        getattr(pr, "title", "") or "",
                        getattr(self, "pr_description", "") or "",
                        max_items=_AC_TRACE_MAX_ITEMS,
                    ) or []
                except Exception:
                    items = []
            if not items:
                return ""
            file_paths = []
            try:
                for f in self.git_provider.get_diff_files() or []:
                    name = f.get("filename") if isinstance(f, dict) else getattr(f, "filename", "")
                    if name:
                        file_paths.append(str(name))
            except Exception:
                file_paths = []
            findings = []
            review = data.get("review") if isinstance(data, dict) else None
            if isinstance(review, dict):
                findings = review.get("key_issues_to_review") or []
            return _ac_traceability_markdown(items, file_paths, findings)
        except Exception as e:
            _pr().get_logger().warning(f"AC traceability skipped: {type(e).__name__}: {e}")
            return ""

    def _attach_shino_context(self) -> None:
        """Gộp an toàn ngữ cảnh Shino vào extra_instructions (không bao giờ vỡ luồng review).

        Chỉ nối ở chunk đầu (không lặp lại): collect_path_based_rules +
        fetch_linked_issues_context ghép vào extra_instructions; extract_developer_suppressions
        lưu vào self._shino_suppressions để bước lọc findings dùng sau.
        """
        if collect_path_based_rules is None or fetch_linked_issues_context is None:
            return
        changed_files = self.remaining_files_list or []
        pr_title = self.git_provider.pr.title if getattr(self.git_provider, "pr", None) else ""
        pr_body = self.pr_description or ""
        try:
            path_rules = collect_path_based_rules(self.git_provider, changed_files) or ""
        except Exception:
            path_rules = ""
        try:
            linked_issues = fetch_linked_issues_context(
                self.git_provider, pr_title, pr_body
            ) or ""
        except Exception:
            linked_issues = ""
        # P2-10: fetch structured AC items once here so the review footer can
        # render the coverage table without a second issue-API roundtrip.
        try:
            if (
                fetch_linked_issue_ac_items is not None
                and _as_bool(self._pr_cfg.get("ac_traceability_enabled", False))
            ):
                self._ac_traceability_items = fetch_linked_issue_ac_items(
                    self.git_provider, pr_title, pr_body, max_items=_AC_TRACE_MAX_ITEMS
                ) or []
        except Exception:
            self._ac_traceability_items = []
        try:
            if extract_developer_suppressions is not None:
                suppressions = extract_developer_suppressions(self.git_provider) or None
            else:
                suppressions = None
        except Exception:
            suppressions = None
        # review_upgrade.format_and_publish_benchmark_review reads the
        # suppressions from the provider, not from this reviewer; mirror them so
        # the consumer actually sees what was extracted here.
        with self._repo_context_attach_lock():
            extra = self.vars.get("extra_instructions", "") or ""
            chunks = [c for c in [path_rules, linked_issues] if c]
            if chunks:
                appended = "\n".join(chunks)
                self.vars["extra_instructions"] = (extra + "\n" + appended).strip() if extra else appended
                self._mark_context_source("repo rules")
            self._shino_suppressions = suppressions
            try:
                self.git_provider._shino_suppressions = suppressions
            except Exception:
                pass

    def _attach_repo_knowledge(self) -> None:
        """Append deterministic repo-knowledge checks to the ``repo_context`` var.

        P3.1: verifies files/imports/classes referenced by the changed files
        actually exist in the repository (local checkout or provider API) and
        surfaces route-registration hints. Gated by
        ``pr_reviewer.repo_context_enabled`` (default true) with per-repo
        allow/deny lists. Idempotent across model fallbacks because vars is
        rebuilt from ``_raw_prompt_vars`` on each attempt — but guard anyway by
        stripping a previously appended block.
        """
        try:
            block = _pr().collect_repo_knowledge(
                self.git_provider,
                changed_paths=self._repo_knowledge_paths(),
                diff_text=self.patches_diff if isinstance(self.patches_diff, str) else "",
            )
        except Exception as e:
            _pr().get_logger().warning(f"Repo knowledge skipped: {type(e).__name__}: {e}")
            return
        if not block:
            return
        with self._repo_context_attach_lock():
            existing = self.vars.get("repo_context", "") or ""
            # vars may already carry a block from an earlier attempt; replace it.
            existing = re.sub(
                r"=== REPO KNOWLEDGE .*?=== END REPO KNOWLEDGE ===",
                "", existing, flags=re.DOTALL,
            ).rstrip()
            self.vars["repo_context"] = f"{existing}\n\n{block}" if existing else block
            self._mark_context_source("repo knowledge")

    def _attach_team_learnings(self) -> None:
        """Append the TEAM FEEDBACK block (P4.2 repo learnings) to ``repo_context``.

        Human replies to our earlier published findings, stored under
        ``repo_memory/learnings/``, are injected as a bounded, explicitly
        untrusted section so recurring rejected patterns and team quotes can
        temper the review. Gated by ``pr_reviewer.learnings_enabled`` (default
        false) and ``pr_reviewer.learnings_max_chars``. Idempotent like
        ``_attach_repo_knowledge``; fails open.
        """
        try:
            if not self._pr_cfg.get("learnings_enabled", False):
                return
            from pr_agent.algo import repo_learnings

            max_chars = int(self._pr_cfg.get("learnings_max_chars", 1500) or 0)
            block = repo_learnings.build_feedback_block(self._repo_slug_for_settings(), max_chars)
        except Exception as e:
            _pr().get_logger().warning(f"Team learnings skipped: {type(e).__name__}: {e}")
            return
        if not block:
            return
        learnings_count = None
        try:
            records = repo_learnings.load_learnings(self._repo_slug_for_settings())
            is_signal = getattr(repo_learnings, "_is_signal", None)
            learnings_count = sum(
                1 for record in records if is_signal is None or is_signal(record))
        except Exception:
            learnings_count = None
        with self._repo_context_attach_lock():
            existing = self.vars.get("repo_context", "") or ""
            existing = re.sub(
                r"=== TEAM FEEDBACK / PAST REVIEW OUTCOMES.*?=== END TEAM FEEDBACK ===",
                "", existing, flags=re.DOTALL,
            ).rstrip()
            self.vars["repo_context"] = f"{existing}\n\n{block}" if existing else block
            self._mark_context_source("team learnings", learnings_count or None)

    def _attach_repo_instructions(self) -> None:
        """Append the repo's own review-instructions file (P0-9) to ``repo_context``.

        The first existing candidate (``.shino-review.md``,
        ``.github/shino-review.md``, ``AGENTS.md``, ``CLAUDE.md``) is read once
        per run from the PR base ref via the provider's file-content API and
        injected as an explicitly untrusted REPO INSTRUCTIONS section. Missing
        files and fetch failures are silent — instructions are optional.
        Idempotent across model fallbacks like ``_attach_repo_knowledge``.
        """
        try:
            if not self._pr_cfg.get("repo_instructions_enabled", True):
                return
            block = getattr(self, "_repo_instructions_block_cache", None)
            if block is None:
                fetch = getattr(self.git_provider, "get_repo_file_content", None)
                root_block = _repo_instructions_block(fetch)
                try:
                    dir_block = _dir_instructions_block(
                        fetch, self._repo_knowledge_paths(),
                        enabled=self._pr_cfg.get("dir_instructions_enabled", True))
                except Exception:
                    dir_block = ""
                block = "\n\n".join(b for b in (root_block, dir_block) if b)
                self._repo_instructions_block_cache = block
        except Exception as e:
            _pr().get_logger().warning(f"Repo instructions skipped: {type(e).__name__}: {e}")
            return
        if not block:
            return
        with self._repo_context_attach_lock():
            existing = self.vars.get("repo_context", "") or ""
            existing = _REPO_INSTRUCTIONS_SECTION_RE.sub("", existing)
            existing = _DIR_INSTRUCTIONS_SECTION_RE.sub("", existing).rstrip()
            self.vars["repo_context"] = f"{existing}\n\n{block}" if existing else block
            self._mark_context_source("repo instructions")

    def _attach_static_triage_context(self) -> None:
        """Append top linter findings to ``repo_context`` before the LLM call.

        Opt-in (``pr_reviewer.static_triage_enabled`` / ``SHINO_STATIC_TRIAGE``):
        runs the configured linters on the changed files with a ~30s wall-clock
        budget and injects the top findings as an untrusted
        ``STATIC_ANALYSIS_FINDINGS`` block so the reviewer can weigh them
        instead of re-deriving style findings itself. The run is cached on
        ``self._static_triage_result`` and reused by ``_apply_static_triage``
        for post-review corroboration, so linters execute at most once per
        review. Idempotent across model fallbacks like the sibling attach
        methods; fails open.
        """
        try:
            if _static_triage is None:
                return
            cfg = self._static_triage_config()
            if cfg is None or not cfg.enabled:
                return
            # Pre-review pass is latency-sensitive: cap the wall-clock budget
            # well below the module default (120s) regardless of env config.
            cfg.total_budget_s = min(cfg.total_budget_s, 30.0)
            # Let linters fall back to on-disk files for incomplete diff
            # content when a local checkout is available.
            try:
                from pr_agent.algo import repo_knowledge as _rk
                root = _rk._local_repo_root(self.git_provider)
            except Exception:
                root = None
            if root is not None:
                cfg.workdir = str(root)
            result = getattr(self, "_static_triage_result", None)
            if result is None or not getattr(result, "enabled", False):
                result = _static_triage.triage_changed_files(
                    self.git_provider.get_diff_files(), cfg)
                self._static_triage_result = result
            _pr().get_logger().info(
                "Static triage pre-review context",
                artifact={
                    "tools": result.tools_used,
                    "files_linted": result.files_linted,
                    "findings": len(result.findings),
                    "warnings": result.warnings[:5],
                    "elapsed_s": round(result.elapsed_s, 2),
                })
            block = _static_triage.format_context_block(result)
            if not block:
                return
            with self._repo_context_attach_lock():
                existing = self.vars.get("repo_context", "") or ""
                existing = re.sub(
                    r"<STATIC_ANALYSIS_FINDINGS>.*?</STATIC_ANALYSIS_FINDINGS>",
                    "", existing, flags=re.DOTALL,
                ).rstrip()
                self.vars["repo_context"] = f"{existing}\n\n{block}" if existing else block
                triage_count = len(getattr(result, "findings", None) or [])
                self._mark_context_source("static triage", triage_count or None)
        except Exception as e:
            _pr().get_logger().warning(
                f"Static triage context skipped: {type(e).__name__}: {e}")

    def _attach_path_instructions(self) -> None:
        """Append per-glob ``pathInstructions`` blocks to ``repo_context``.

        CodeRabbit parity: ``.shino-review.json`` (or ``.coderabbit.yaml``)
        ``pathInstructions`` entries whose glob matches at least one changed
        file are rendered as ``### Path instructions: <glob>`` sections. The
        matching/dedupe/size-cap logic lives in
        ``repo_review_config.path_instruction_blocks``; this method only
        enumerates the changed files and merges the result into the var.
        Idempotent like the sibling attach methods; fails open.
        """
        try:
            cfg = self._repo_review_config()
            if not cfg.get("pathInstructions"):
                return
            blocks = repo_review_config.path_instruction_blocks(
                cfg, self._repo_knowledge_paths())
        except Exception as e:
            _pr().get_logger().warning(
                f"Path instructions skipped: {type(e).__name__}: {e}")
            return
        if not blocks:
            return
        block = "\n\n".join(blocks)
        with self._repo_context_attach_lock():
            existing = self.vars.get("repo_context", "") or ""
            # vars may already carry blocks from an earlier attempt; strip them.
            existing = re.sub(
                r"(?ms)^### Path instructions: [^\n]*\n.*?(?=^### Path instructions:|\Z)",
                "", existing,
            ).rstrip()
            self.vars["repo_context"] = f"{existing}\n\n{block}" if existing else block
            self._mark_context_source("path instructions")

    def _attach_custom_rules(self) -> None:
        """Append ``customRules``/``exclusions`` blocks to ``repo_context``.

        Graphite parity: team-managed plain-language rules and review
        exclusions from ``.shino-review.json`` (or ``.coderabbit.yaml``).
        Rendering/caps live in ``repo_review_config.custom_rules_context``;
        this method only injects the result. Idempotent; fails open.
        """
        try:
            block = repo_review_config.custom_rules_context(self._repo_review_config())
        except Exception as e:
            _pr().get_logger().warning(
                f"Custom rules skipped: {type(e).__name__}: {e}")
            return
        if not block:
            return
        with self._repo_context_attach_lock():
            existing = self.vars.get("repo_context", "") or ""
            # vars may already carry the block from an earlier attempt; strip it.
            existing = re.sub(
                r"(?ms)^### Custom rules\n.*?(?=^### |\Z)", "", existing
            ).rstrip()
            self.vars["repo_context"] = f"{existing}\n\n{block}" if existing else block
            self._mark_context_source("custom rules")

    async def _attach_review_contexts(self) -> None:
        """Run the independent context attaches concurrently.

        Each attach does its own I/O (provider file reads, linter runs, repo
        scans) and merges its block into ``self.vars`` at the end; the merge
        is serialized by ``_repo_context_attach_lock`` inside each method, so
        parallel execution cannot lose appends. There is no ordering
        dependency between them. An unexpected exception still fails the
        attempt exactly as the old sequential calls did: the first failure in
        attach order is re-raised once every worker has finished.
        """
        # Pre-create the sources dict so concurrent _mark_context_source calls
        # cannot race on its lazy initialization.
        if getattr(self, "_context_sources", None) is None:
            self._context_sources = {}
        self._context_attach_lock = threading.Lock()
        attach_methods = (
            self._attach_shino_context,
            self._attach_repo_knowledge,
            self._attach_team_learnings,
            self._attach_repo_instructions,
            self._attach_static_triage_context,
            self._attach_path_instructions,
            self._attach_custom_rules,
        )
        results = await asyncio.gather(
            *(asyncio.to_thread(fn) for fn in attach_methods),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, BaseException):
                raise result

    def _repo_knowledge_paths(self) -> list[str]:
        try:
            paths = self.git_provider.get_pr_file_paths()
        except Exception:
            paths = None
        if not paths:
            try:
                paths = [f.filename for f in (self.git_provider.get_diff_files() or [])]
            except Exception:
                paths = []
        # GitHub returns PullRequestFile objects here, not bare strings.
        out = []
        for p in paths or []:
            if isinstance(p, str):
                out.append(p)
            elif getattr(p, "filename", None):
                out.append(p.filename)
        return out

    def _pr_size_files(self) -> int:
        """Changed-file count for the merge-risk factor hint; 0 when unknown."""
        value = (getattr(self, "vars", None) or {}).get("num_pr_files")
        if isinstance(value, int) and not isinstance(value, bool):
            return value
        try:
            return len(self.git_provider.get_diff_files() or [])
        except Exception:
            return 0

    def _pr_size_hunks(self) -> int:
        """Diff hunk count (``@@`` headers) for the merge-risk factor hint."""
        diff = self.patches_diff if isinstance(self.patches_diff, str) else ""
        if not diff:
            return 0
        try:
            return len(re.findall(r"(?m)^@@", diff))
        except Exception:
            return 0

    def _evaluate_quality_gate(self, issues) -> dict | None:
        """SonarQube-style deterministic gate over the verified findings.

        Returns None when the gate is disabled (global
        ``pr_reviewer.quality_gate_enabled`` or repo ``qualityGate.enabled``
        override); otherwise the evaluate_gate result dict, including a
        ``"skipped"`` status for tiny diffs under ignoreSmallPrs.
        """
        repo_cfg = self._repo_review_config()
        section = _pr().get_settings().pr_reviewer
        if not gate_enabled(repo_cfg, section):
            return None
        num_hunks = self._pr_size_hunks()
        if should_skip_small(repo_cfg, section, num_hunks):
            return {"status": "skipped", "reason": "small_pr",
                    "failed": [], "metrics": {}}
        conditions = resolve_conditions(repo_cfg.get("qualityGate"))
        return evaluate_gate(issues, score=self._merge_readiness_score,
                             conditions=conditions)

    def _repo_slug_for_settings(self) -> str:
        try:
            pr_url = self.git_provider.get_pr_url() or ""
        except Exception:
            pr_url = ""
        if not pr_url:
            pr_url = getattr(getattr(self.git_provider, "pr", None), "url", "") or ""
        try:
            from pr_agent.servers.review_upgrade import repo_slug_from_url

            return repo_slug_from_url(pr_url)
        except Exception:
            return ""
