"""Second-pass verification chain: business-logic pass, LLM finding
verification, static triage, existence check, pre-existing tiering
and confidence gating. Patched symbols resolve via ``_pr()``."""

from pr_agent.algo.finding_verifier import (
    ORIGIN_PRE_EXISTING,
    normalize_finding_origin,
    resolve_confidence_threshold,
)
from pr_agent.algo.review_finding_state import normalize_findings
from pr_agent.algo.run_details import stage_scope
from pr_agent.algo.severity import classify_issue_severity
from pr_agent.tools.review.status_helpers import _redact_prompt_text


def _pr():
    """Root pr_reviewer namespace: patched symbols resolve at call time."""
    from pr_agent.tools import pr_reviewer as _ns

    return _ns


try:  # static triage is opt-in; a broken module must never break reviews
    from pr_agent.algo import static_triage as _static_triage
except Exception:  # pragma: no cover
    _static_triage = None

try:  # deterministic existence check; a broken module must never break reviews
    from pr_agent.algo import existence_check as _existence_check
except Exception:  # pragma: no cover
    _existence_check = None

try:  # opt-in business-flow pass; a broken module must never break reviews
    from pr_agent.algo import business_logic_review as _business_logic
except Exception:  # pragma: no cover
    _business_logic = None


class VerificationMixin:
    def _business_logic_pass_diff(self) -> str:
        """The diff text the business-logic pass re-reads.

        Chunked reviews split the diff into per-chunk prompts; join them so
        the pass sees the same coverage the merged review did. Single-call
        reviews pass ``patches_diff`` unchanged.
        """
        chunks = getattr(self, "_chunked_patches_diff_list", None)
        if isinstance(chunks, list) and chunks:
            return "\n\n".join(chunk for chunk in chunks if isinstance(chunk, str) and chunk)
        return self.patches_diff if isinstance(self.patches_diff, str) else ""

    def _run_business_logic_pass(self, data: dict) -> None:
        """P4.1: opt-in second pass hunting business-flow / functional defects.

        One extra model call over the same diff plus the already-built
        ``repo_context`` var (PROJECT CONTEXT + REPO KNOWLEDGE — passed through,
        never recomputed). New findings are deduplicated against the existing
        ``key_issues_to_review`` list and appended BEFORE finding verification,
        so they go through the same REFUTED/confidence gating as primary
        findings. Fails open: any error leaves the review untouched.
        """
        try:
            if _business_logic is None:
                return
            if not _business_logic.is_enabled(_pr().get_settings().pr_reviewer):
                return
            review = data.get("review") if isinstance(data, dict) else None
            if not isinstance(review, dict):
                return
            issues = review.get("key_issues_to_review")
            if not isinstance(issues, list):
                issues = []
            diff_text = self._business_logic_pass_diff()
            if not diff_text.strip():
                return
            vars_ = getattr(self, "vars", None) or {}
            pr = getattr(getattr(self, "git_provider", None), "pr", None)
            with stage_scope("business_logic"):
                result = _business_logic.collect_business_logic_findings(
                    diff_text,
                    repo_context=vars_.get("repo_context", "") or "",
                    existing_findings=issues,
                    title=_redact_prompt_text(getattr(pr, "title", "") or ""),
                    description=getattr(self, "pr_description", "") or "",
                    # extra_instructions carries the response-language directive
                    # appended by pr_agent.py, so pass findings match the primary
                    # review's language convention.
                    extra_instructions=vars_.get("extra_instructions", "") or "",
                    ai_handler=getattr(self, "ai_handler", None),
                    config=_pr().get_settings().pr_reviewer,
                )
            new_findings = getattr(result, "findings", None) or []
            if not new_findings:
                if getattr(result, "error", None):
                    _pr().get_logger().warning(
                        f"Business-logic pass failed open: {result.error}",
                        artifact={"stats": getattr(result, "stats", {})})
                return
            issues.extend(new_findings)
            review["key_issues_to_review"] = issues
            _pr().get_logger().info(
                "Business-logic pass added findings",
                artifact={"added": len(new_findings), "stats": getattr(result, "stats", {})})
        except Exception as e:
            _pr().get_logger().warning(
                f"Business-logic pass skipped after an unexpected error: {type(e).__name__}: {e}")

    def _verify_review_findings(self, data: dict) -> None:
        """Verify ``key_issues_to_review`` findings against the diff in a second LLM pass.

        Port of the owlet-lens verifier: one cheap-model call re-reads each
        finding against the diff it came from and drops REFUTED ones. The
        verifier itself fails open; this wrapper adds a second fail-open layer
        so a verification problem can never block or alter a review beyond
        dropping refuted findings. ``security_concerns`` is a free-text verdict
        string, not a findings list, so it is intentionally not verified.
        """
        try:
            review = data.get("review") if isinstance(data, dict) else None
            issues = review.get("key_issues_to_review") if isinstance(review, dict) else None
            if not isinstance(issues, list) or not issues:
                return
            if not _pr()._finding_verification_enabled(_pr().get_settings().pr_reviewer):
                return
            if self._verification_skipped_for_tiny_pr():
                return
            extra_context = ""
            try:
                from pr_agent.algo.crossfile_context import collect_crossfile_context

                extra_context = collect_crossfile_context(
                    issues,
                    self.patches_diff if isinstance(self.patches_diff, str) else "",
                    repo_root=getattr(self.git_provider, "repo_path", None),
                    repo_slug=self._repo_slug_for_settings(),
                )
            except Exception as e:
                _pr().get_logger().warning(f"Cross-file context skipped: {type(e).__name__}: {e}")
            try:
                from pr_agent.algo.verifier_repo_context import collect_verifier_repo_context

                repo_context = collect_verifier_repo_context(
                    issues,
                    self.patches_diff if isinstance(self.patches_diff, str) else "",
                    repo_root=getattr(self.git_provider, "repo_path", None),
                    repo_slug=self._repo_slug_for_settings(),
                    config=_pr().get_settings().pr_reviewer,
                    git_provider=self.git_provider,
                )
                if repo_context:
                    extra_context = (f"{extra_context}\n\n{repo_context}"
                                     if extra_context else repo_context)
            except Exception as e:
                _pr().get_logger().warning(f"Verifier repo context skipped: {type(e).__name__}: {e}")
            if extra_context:
                self._mark_context_source("cross-file context")
            with stage_scope("verify"):
                result = _pr().verify_findings(
                    issues,
                    self.patches_diff,
                    ai_handler=self.ai_handler,
                    config=_pr().get_settings().pr_reviewer,
                    extra_context=extra_context or None,
                )
            review["key_issues_to_review"] = result.kept
            self._propagate_verification_metadata(issues, result)
            self._apply_finding_confidence_gating(issues, result, review)
            self._apply_preexisting_tiering(review)
            stats = result.stats or {}
            _pr().get_logger().info(
                "Finding verification pass completed",
                artifact={
                    "total": stats.get("total"),
                    "kept": stats.get("kept"),
                    "dropped": stats.get("dropped"),
                    "batches": stats.get("batches"),
                    "model": stats.get("model"),
                },
            )
            if result.error:
                _pr().get_logger().warning(f"Finding verification failed open: {result.error}")
        except Exception as e:
            _pr().get_logger().warning(
                f"Finding verification skipped after an unexpected error: {type(e).__name__}: {e}")

    def _static_triage_config(self):
        """Build the triage config; enabled by [pr_reviewer].static_triage_enabled
        or SHINO_STATIC_TRIAGE=1 (the module's own env switch)."""
        if _static_triage is None:
            return None
        cfg = _static_triage.StaticTriageConfig.from_env()
        flag = self._pr_cfg.get("static_triage_enabled", False)
        if isinstance(flag, str):
            flag = flag.strip().lower() in ("1", "true", "on", "yes", "enabled")
        cfg.enabled = bool(cfg.enabled or flag)
        if not cfg.enabled:
            # Skip the repo-config lookup entirely when triage is off — it can
            # cost a provider file-API call per review.
            return cfg
        # Repo-config ``tools`` toggles override the env/default tool
        # selection for this repo (absent key -> None -> untouched).
        try:
            override = _static_triage.enabled_tools_override(
                self._repo_review_config())
        except Exception:
            override = None
        if override is not None:
            cfg.tools = sorted(override)
        return cfg

    def _apply_static_triage(self, data: dict) -> None:
        """Corroborate LLM findings against deterministic linter findings.

        Opt-in (``static_triage_enabled`` / ``SHINO_STATIC_TRIAGE``). Runs the
        configured linters on the PR's changed files and, for every
        ``key_issues_to_review`` finding that a linter also flags (same file,
        line within tolerance, message/rule overlap), adds a
        ``static_triage_corroboration`` block with the matching linter
        findings. Findings are annotated, never dropped or reordered —
        fail-open toward reporting. Runs after finding verification so the
        verifier's kept/dropped decisions are unaffected.
        """
        try:
            if _static_triage is None:
                return
            review = data.get("review") if isinstance(data, dict) else None
            issues = review.get("key_issues_to_review") if isinstance(review, dict) else None
            if not isinstance(issues, list) or not issues:
                return
            cfg = self._static_triage_config()
            if cfg is None or not cfg.enabled:
                return
            # Reuse the pre-review run when _attach_static_triage_context
            # already executed the linters for this review.
            result = getattr(self, "_static_triage_result", None)
            if result is None or not getattr(result, "enabled", False):
                result = _static_triage.triage_changed_files(
                    self.git_provider.get_diff_files(), cfg)
                self._static_triage_result = result
            _pr().get_logger().info(
                "Static triage completed",
                artifact={
                    "enabled": result.enabled,
                    "tools": result.tools_used,
                    "files_linted": result.files_linted,
                    "findings": len(result.findings),
                    "warnings": result.warnings[:5],
                    "elapsed_s": round(result.elapsed_s, 2),
                })
            if not result.findings:
                return
            corroborated = 0
            for issue in issues:
                if not isinstance(issue, dict):
                    continue
                matched = [f for f in result.findings
                           if _static_triage.match_llm_finding(issue, [f], cfg)]
                if matched:
                    issue["static_triage_corroboration"] = {
                        "matched_by": sorted({f.source_tool for f in matched}),
                        "evidence": [f.one_line() for f in matched[:5]],
                    }
                    corroborated += 1
            if corroborated:
                _pr().get_logger().info(
                    "Static triage corroborated LLM findings",
                    artifact={"corroborated": corroborated, "total": len(issues)})
        except Exception as e:
            _pr().get_logger().warning(
                f"Static triage skipped after an unexpected error: {type(e).__name__}: {e}")

    def _apply_existence_check(self, data: dict) -> None:
        """Deterministic existence verification (P3.2), opt-out.

        Runs after LLM finding verification/triage and before the structured
        snapshot, so every downstream consumer (JSON output, finding state,
        inline comments, benchmark markdown) sees the same final list. Two
        deterministic passes against a local repo view (local checkout or a
        shallow clone):

        * pre-review: references in ADDED diff lines (require/include paths,
          relative imports, class/route-handler refs, SQL tables) that do not
          exist are appended as ``[P1] Missing file/symbol reference``
          findings;
        * post-review: findings claiming something is "undefined"/"missing"/
          "not registered" are re-checked; claims the repo contradicts are
          dropped, unverifiable ones kept (optionally annotated).

        Gated by ``[pr_reviewer].existence_check_enabled`` (default true) and
        fails open on any error.
        """
        try:
            if _existence_check is None:
                return
            stats = _existence_check.apply_existence_check(data, self.git_provider)
            if stats and not stats.get("skipped") and any(
                    stats.get(k) for k in ("pre_findings", "post_verified", "post_dropped", "post_uncertain")):
                _pr().get_logger().info("Existence check completed", artifact=stats)
        except Exception as e:
            _pr().get_logger().warning(
                f"Existence check skipped after an unexpected error: {type(e).__name__}: {e}")

    def _propagate_verification_metadata(self, issues: list, result) -> None:
        """Attach per-finding verifier output to the finding dicts.

        ``finding["verification"]`` carries the verdict, calibrated confidence
        and (when the tier is on) origin so downstream consumers — JSON output,
        eval harnesses — can see what the verifier decided without re-running
        it. The finding objects are shared with ``result.kept``, so REFUTED
        (dropped) findings simply never surface. Additive key only; it does
        not affect fingerprinting, which reads a fixed field set.
        """
        verdict_by_index = {
            verdict.index: verdict
            for verdict in (getattr(result, "verdicts", None) or [])
        }
        for index, finding in enumerate(issues):
            if not isinstance(finding, dict):
                continue
            verdict = verdict_by_index.get(index)
            if verdict is None:
                continue
            meta = {"verdict": str(verdict.verdict)}
            if verdict.confidence is not None:
                meta["confidence"] = verdict.confidence
            if verdict.origin:
                meta["origin"] = verdict.origin
            finding["verification"] = meta

    def _apply_preexisting_tiering(self, review: dict) -> None:
        """Demote findings classified as pre-existing to the ``[Pre-existing]`` tier.

        Origin comes from the verifier verdict first, then the generator's own
        ``origin`` field. Pre-existing findings stay published (they are real
        defects, just not introduced by this PR) but carry the triage label so
        renderers and the CI gate treat them as non-blocking noise — the same
        contract ``[Informational]`` already has.
        """
        issues = review.get("key_issues_to_review") if isinstance(review, dict) else None
        if not isinstance(issues, list):
            return
        demoted = 0
        for issue in issues:
            if not isinstance(issue, dict):
                continue
            origin = normalize_finding_origin(issue.get("origin"))
            if origin is None:
                verification = issue.get("verification")
                if isinstance(verification, dict):
                    origin = normalize_finding_origin(verification.get("origin"))
            if origin != ORIGIN_PRE_EXISTING:
                continue
            issue["origin"] = ORIGIN_PRE_EXISTING
            try:
                header = str(issue.get("issue_header") or "")
                if "[Pre-existing]" not in header:
                    issue["issue_header"] = f"[Pre-existing] {header}".strip()
                    demoted += 1
            except Exception:
                pass
        if demoted:
            _pr().get_logger().info(
                "Pre-existing tier demoted findings",
                artifact={"demoted": demoted})

    @staticmethod
    def _finding_confidence_threshold(finding, default_threshold: float) -> float:
        """Per-severity confidence cutoff; falls back to the flat threshold.

        ``[pr_reviewer].finding_confidence_thresholds`` may map P0-P3 to their
        own cutoffs (higher severities a lower bar for recall, lower severities
        a higher bar for FP suppression). Any failure resolves to the flat
        threshold so gating never breaks a review.
        """
        try:
            header = str(finding.get("issue_header") if isinstance(finding, dict)
                         else getattr(finding, "issue_header", "") or "")
            content = str(finding.get("issue_content") if isinstance(finding, dict)
                          else getattr(finding, "issue_content", "") or "")
            severity = classify_issue_severity(header, content)
            return resolve_confidence_threshold(getattr(severity, "p_code", None))
        except Exception:
            return default_threshold

    def _apply_finding_confidence_gating(self, issues: list, result, review: dict) -> None:
        """Demote or drop findings whose calibrated confidence is below threshold.

        Confidence comes from the verifier's per-finding verdict when present,
        else the finding's own ``confidence`` field (0.0-1.0). Missing or
        unparseable confidence keeps the finding — gating fails open.

        ``[pr_reviewer].finding_confidence_threshold`` (default 0.4) is the
        cutoff; ``finding_confidence_action`` is "demote" (default: prefix the
        header with the existing ``[Informational]`` triage label) or "drop"
        (remove the finding from ``key_issues_to_review`` entirely).
        """
        try:
            threshold = float(self._pr_cfg.get("finding_confidence_threshold", 0.4))
        except (TypeError, ValueError):
            threshold = 0.4
        if not 0.0 < threshold <= 1.0:
            return
        action = str(self._pr_cfg.get("finding_confidence_action", "demote")).strip().lower()
        if action not in ("demote", "drop"):
            action = "demote"
        verdict_confidence = {
            verdict.index: verdict.confidence
            for verdict in (getattr(result, "verdicts", None) or [])
        }
        drop_ids = set()
        gated = 0
        for index, finding in enumerate(issues):
            confidence = verdict_confidence.get(index)
            if confidence is None:
                try:
                    confidence = (finding.get("confidence") if isinstance(finding, dict)
                                  else getattr(finding, "confidence", None))
                except Exception:
                    confidence = None
            if confidence is None:
                continue
            try:
                confidence = float(confidence)
            except (TypeError, ValueError):
                continue
            finding_threshold = self._finding_confidence_threshold(finding, threshold)
            if not 0.0 <= confidence < finding_threshold:
                continue
            gated += 1
            if action == "drop":
                drop_ids.add(id(finding))
            else:
                try:
                    header = str(finding.get("issue_header") if isinstance(finding, dict)
                                 else getattr(finding, "issue_header", "") or "")
                    if "[Informational]" not in header:
                        new_header = f"[Informational] {header}".strip()
                        if isinstance(finding, dict):
                            finding["issue_header"] = new_header
                        else:
                            finding.issue_header = new_header
                except Exception:
                    pass
        if drop_ids:
            review["key_issues_to_review"] = [
                finding for finding in (review.get("key_issues_to_review") or [])
                if id(finding) not in drop_ids
            ]
        if gated:
            _pr().get_logger().info(
                "Finding confidence gating applied",
                artifact={"action": action, "threshold": threshold, "gated": gated})

    def _chunked_findings_for_state(
        self, published: list[dict], previous_state: dict | None
    ) -> tuple[list[dict], bool]:
        """Pick the findings of a chunked review that the state is reconciled against.

        The merge cuts the findings to `num_max_findings`, but a cut finding is a known one, so
        it is matched against the state: an active one stays active and a resolved one reopens.
        A new cut finding stays out until a later review publishes it, because the state reaches
        the next review as already reported. Also returns whether an issue could not be tracked.
        """
        all_findings = self._review_findings_from_data({"review": {"key_issues_to_review": self.review_all_issues}})
        wanted = {finding["finding_id"] for finding in normalize_findings(published)}
        wanted.update(finding["finding_id"] for finding in (previous_state or {}).get("findings", []))
        findings = [finding for finding in normalize_findings(all_findings) if finding["finding_id"] in wanted]
        return findings, len(all_findings) < len(self.review_all_issues)

    def _verification_skipped_for_tiny_pr(self) -> bool:
        """``pr_reviewer.tiny_pr_hunks_threshold`` > 0 skips the verifier LLM pass
        on diffs smaller than the threshold (default 0 = disabled).

        Only the finding-verification stage is skipped; repo_context and every
        other review stage are unaffected. A diff with no hunks never qualifies,
        so a diff-fetch failure cannot silently skip verification of real findings.
        """
        try:
            threshold = int(self._pr_cfg.get("tiny_pr_hunks_threshold", 0) or 0)
        except (TypeError, ValueError):
            threshold = 0
        if threshold <= 0:
            return False
        num_hunks = self._pr_size_hunks()
        if 0 < num_hunks < threshold:
            _pr().get_logger().info(
                "Skipping finding verification for tiny PR",
                artifact={"hunks": num_hunks, "tiny_pr_hunks_threshold": threshold})
            return True
        return False
