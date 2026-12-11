"""Deterministic existence verification for PR reviews (P3.2).

WHY
===
Diff-only review cannot see the repository tree, so it misses the bug class
where added code references files, classes, tables, or route handlers that do
not exist (the library-management PR#270 pattern: ``require_once`` of a
missing model, a wrong column name, an unregistered route). This module checks
those references deterministically — no LLM, no tokens — against a local view
of the repository and injects high-confidence misses as engine-generated
``key_issues_to_review`` findings. It also re-checks published findings that
claim something is "undefined"/"missing"/"not registered" and drops the ones
the repository contradicts.

REPO ACCESS
===========
``resolve_repo_root`` resolves a local checkout in this order:

1. ``[pr_reviewer].existence_check_repo_path`` (or ``EXISTENCE_CHECK_REPO`` env).
2. ``git_provider.repo_path`` — providers that already run on a local clone
   (e.g. ``LocalGitProvider``).
3. A shallow ``git clone --depth 1`` of the PR repository into a temp dir,
   using the provider's ``_prepare_clone_url_with_token`` for credentials.
   The clone is removed when the check finishes.

Every failure path returns ``None`` and the check is skipped (fail-open).

PRECISION
=========
Only HIGH-confidence misses are reported:

* ``require``/``include`` paths that resolve to no file in the repo or the diff.
* Relative JS/TS imports (``./x``, ``../x``) with no matching file.
* ``use`` imports, ``new X(``, ``X::``, ``extends``/``implements`` and route
  handler classes — flagged only when the name resolves under a composer
  ``autoload.psr-4`` prefix (directly or via a ``use`` alias visible in the
  diff) AND the expected file is absent AND no ``class|interface|trait|enum``
  definition exists anywhere. Names outside autoload prefixes are treated as
  vendor/framework classes and skipped; bare short names are checked against
  repo-wide definitions only.
* SQL table names (``FROM``/``JOIN``/``INTO``/``UPDATE``/``TABLE``) that appear
  nowhere in the repository and nowhere in the diff — a new table created by
  the same PR is therefore not flagged.

POST-REVIEW VERIFICATION
========================
``verify_finding_claims`` inspects each finding for non-existence claims
("undefined", "does not exist", "not registered", "missing", ...), extracts
the identifier the claim is about, and returns ``verified`` (the missing thing
is indeed absent — keep), ``dropped`` (the thing verifiably exists — the claim
is refuted) or ``uncertain`` (no deterministic check — keep, never silently
dropped). Only file existence and symbol definitions count as positive
existence evidence; a mere text mention is not enough to refute a claim.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from pr_agent.config_loader import get_settings
from pr_agent.log import get_logger

from .existence_context_checks import _check_repo_context
from .existence_index_cache import (
    _clone_cache_dir,
    _clone_cache_fresh,
    _index_cache_root,
    _index_cache_ttl,
    _prune_cache_root,
)
from .existence_repo_index import _RepoIndex
from .existence_rules import (
    DEFAULT_CLONE_TIMEOUT_SECONDS,
    DEFAULT_INDEX_CACHE_TTL_SECONDS,
    DEFAULT_MAX_REFERENCES,
    ENV_REPO_OVERRIDE,
    FINDING_HEADER,
    FINDING_SEVERITY,
    SETTING_ANNOTATE_UNCERTAIN,
    SETTING_CLONE_TIMEOUT,
    SETTING_MAX_FINDINGS,
    SETTING_MAX_REFS,
    SETTING_REPO_PATH,
    _VERDICT_DROPPED,
    _VERDICT_UNCERTAIN,
    _VERDICT_VERIFIED,
    _PHP_EXTS,
    _class_ref_exists,
    _extract_claim_target,
    _extract_references,
    _file_attr,
    _file_ext,
    _file_ref_exists,
    _finding_text,
    _has_existence_claim,
    _php_file_context,
    _setting_bool,
    _setting_int,
    _table_defined_in_diff,
    _target_exists,
)

def is_enabled(config: Any = None) -> bool:
    """``[pr_reviewer].existence_check_enabled`` — default TRUE."""
    if config is None:
        try:
            config = get_settings().pr_reviewer
        except Exception:
            config = {}
    return _setting_bool(config, "existence_check_enabled", True)

def _check_with_index(diff_files: list, index: _RepoIndex) -> list[dict]:
    """Core scan against an already-built index (also used by tests)."""
    diff_paths = {str(_file_attr(fp, "filename", "path") or "") for fp in diff_files or []}
    diff_paths.discard("")
    index.add_files(diff_paths)

    try:
        max_refs = _setting_int(get_settings().pr_reviewer, SETTING_MAX_REFS,
                                DEFAULT_MAX_REFERENCES)
    except Exception:
        max_refs = DEFAULT_MAX_REFERENCES
    refs, added_text = _extract_references(diff_files, max_refs)

    class_short_names = {
        _short_name(r.value[4:] if r.value.startswith("use:") else r.value)
        for r in refs if r.kind == "class"
    }
    defined = index.defined_symbols(class_short_names) if class_short_names else set()
    table_names = [r.value for r in refs if r.kind == "table"]
    mentioned = index.mentioned_symbols(table_names) if table_names else set()

    # Per-file PHP context (namespace + use-alias map) from head_file when
    # available, else added lines only.
    ctx_by_file: dict[str, dict] = {}
    for fp in diff_files or []:
        filename = str(_file_attr(fp, "filename", "path") or "")
        if filename and _file_ext(filename) in _PHP_EXTS:
            try:
                ctx_by_file[filename] = _php_file_context(fp)
            except Exception:
                ctx_by_file[filename] = {"namespace": "", "aliases": {}}

    try:
        max_findings = _setting_int(get_settings().pr_reviewer, SETTING_MAX_FINDINGS, 10)
    except Exception:
        max_findings = 10
    if max_findings <= 0:
        return []

    findings: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for ref in refs:
        if len(findings) >= max_findings:
            break
        key = (ref.kind, ref.value, ref.file)
        if key in seen:
            continue
        seen.add(key)

        if ref.kind == "file":
            if _file_ref_exists(index, ref, diff_paths):
                continue
            display = ref.value[4:] if ref.value.startswith("dir:") else ref.value
            how = ("import" if display.startswith(("./", "../"))
                   else "require/include (relative to file)" if ref.value.startswith("dir:")
                   else "require/include")
            content = (
                f"The added code references `{display}` via {how}, but no such file "
                "exists in the repository. This fails at runtime (e.g. a fatal "
                "\"failed opening required\" error or a module-resolution error)."
            )
        elif ref.kind == "table":
            name = ref.value
            if name in mentioned or _table_defined_in_diff(name, added_text):
                continue  # referenced by the repo or created by this same PR
            content = (
                f"The added SQL references table `{name}`, but that identifier does not "
                "appear anywhere in the repository — no migration, model, schema, or "
                "other query defines it. Verify the table name."
            )
        else:  # class
            exists = _class_ref_exists(
                index, ref.value, ctx_by_file.get(ref.file, {"namespace": "", "aliases": {}}), defined)
            if exists is not False:
                continue  # True or unverifiable (vendor/outside autoload) → skip
            label = ref.value[4:] if ref.value.startswith("use:") else ref.value
            content = (
                f"The added code references `{label}`, but no matching class/interface/"
                "trait definition or autoloadable file exists in the repository. "
                "Verify the import or class name."
            )

        findings.append({
            "relevant_file": ref.file,
            "issue_header": FINDING_HEADER,
            "issue_content": content,
            "severity": FINDING_SEVERITY,
            "start_line": ref.line,
            "end_line": ref.line,
        })

    # --- P3.6 repo-context checks -----------------------------------------
    # Model column/property mismatches, array-vs-object finder returns and
    # missing route registrations. Each sub-check is settings-gated,
    # independently fail-open and capped; the shared max-findings budget
    # still applies to the combined list.
    try:
        findings.extend(_check_repo_context(diff_files, index, ctx_by_file))
    except Exception as e:
        get_logger().debug(f"existence_check: repo-context checks failed: {e}")
    return findings[:max_findings]

def check_diff_references(diff_files: list, repo_root: str | Path | _RepoIndex) -> list[dict]:
    """Scan ADDED diff lines for references missing from the repo.

    ``repo_root`` may be a local checkout path or a pre-built ``_RepoIndex``.
    Returns finding dicts in ``key_issues_to_review`` shape. Deterministic —
    no LLM, no network beyond local git/FS probes.
    """
    index = repo_root if isinstance(repo_root, _RepoIndex) else _RepoIndex(repo_root, cache_root=_index_cache_root())
    try:
        return _check_with_index(diff_files or [], index)
    finally:
        try:
            index.save_cache()
        except Exception:
            pass

def verify_finding_claims(findings: list, repo_root: str | Path | _RepoIndex | None = None,
                          git_provider: Any = None) -> list[dict]:
    """Verify non-existence claims in review findings against the repo.

    Returns ``{"index", "verdict", "target", "detail"}`` per finding that
    carries a claim; findings without one are omitted. Never raises.
    """
    results: list[dict] = []
    claim_findings = [(i, f) for i, f in enumerate(findings or [])
                      if _has_existence_claim(_finding_text(f))]
    if not claim_findings:
        return results

    root = repo_root
    if root is None and git_provider is not None:
        root = _provider_repo_path(git_provider)
    if root is None:
        return [{"index": i, "verdict": _VERDICT_UNCERTAIN, "target": None,
                 "detail": "no repository view available"} for i, _ in claim_findings]
    try:
        index = root if isinstance(root, _RepoIndex) else _RepoIndex(root, cache_root=_index_cache_root())
    except Exception as e:
        get_logger().debug(f"existence_check: index init failed: {e}")
        return [{"index": i, "verdict": _VERDICT_UNCERTAIN, "target": None,
                 "detail": "repository index unavailable"} for i, _ in claim_findings]

    for i, finding in claim_findings:
        target = _extract_claim_target(_finding_text(finding))
        verdict = _VERDICT_UNCERTAIN
        detail = "no checkable identifier in claim"
        if target:
            try:
                exists = _target_exists(index, target)
            except Exception as e:
                exists = None
                detail = f"check failed: {type(e).__name__}"
            if exists is True:
                verdict, detail = _VERDICT_DROPPED, f"`{target}` exists in the repository"
            elif exists is False:
                verdict, detail = _VERDICT_VERIFIED, f"`{target}` confirmed absent"
            else:
                verdict, detail = _VERDICT_UNCERTAIN, f"`{target}` not deterministically checkable"
        results.append({"index": i, "verdict": verdict, "target": target, "detail": detail})
    try:
        index.save_cache()
    except Exception:
        pass
    return results

def _provider_repo_path(git_provider: Any) -> str | None:
    """Local checkout when one already exists: env override, configured path,
    or ``git_provider.repo_path`` (local provider)."""
    override = os.environ.get(ENV_REPO_OVERRIDE, "").strip()
    if override and Path(override).is_dir():
        return override
    try:
        configured = get_settings().pr_reviewer.get(SETTING_REPO_PATH, "")
    except Exception:
        configured = ""
    if isinstance(configured, str) and configured.strip() and Path(configured.strip()).is_dir():
        return configured.strip()
    repo_path = getattr(git_provider, "repo_path", None)
    if repo_path is not None:
        try:
            p = Path(repo_path)
            if p.is_dir():
                return str(p)
        except Exception:
            pass
    return None


def _clone_url_for(git_provider: Any) -> str | None:
    """Token-bearing clone URL for the PR repository, or None."""
    try:
        pr_url = git_provider.get_pr_url()
    except Exception:
        pr_url = getattr(git_provider, "pr_url", None) or getattr(git_provider, "html_url", None)
    if not pr_url:
        return None
    repo_url = None
    try:
        repo_url = git_provider.get_git_repo_url(str(pr_url))
    except Exception:
        repo_url = None
    if not repo_url:
        repo_url = str(getattr(git_provider, "repo_url", "") or "") or None
    if not repo_url:
        return None
    try:
        return git_provider._prepare_clone_url_with_token(repo_url)
    except Exception as e:
        get_logger().debug(f"existence_check: clone url prep failed: {e}")
        return None


def _git_clone(clone_url: str, dest: str, branch: str | None, timeout: int) -> bool:
    """Shallow clone; the credential rides in env config (never argv),
    mirroring ``GitProvider._clone_inner`` but WITHOUT ``--filter=blob:none``
    so file contents are greppable."""
    try:
        from pr_agent.git_providers.git_provider import (
            _URL_USERINFO_RE, _clone_authorization_header, get_git_ssl_env)
        env = get_git_ssl_env()
        clean_url = _URL_USERINFO_RE.sub(lambda m: m.group("scheme"), clone_url)
        auth = _clone_authorization_header(clone_url)
        if clean_url != clone_url and auth is not None:
            try:
                inherited = int(env.get("GIT_CONFIG_COUNT", "0"))
            except ValueError:
                inherited = 0
            env = {
                **env,
                f"GIT_CONFIG_KEY_{inherited}": "http.extraHeader",
                f"GIT_CONFIG_VALUE_{inherited}": auth,
                "GIT_CONFIG_COUNT": str(inherited + 1),
            }
        cmd = ["git", "clone", "--depth", "1"]
        if branch:
            cmd += ["--branch", branch]
        cmd += ["--single-branch", clean_url, dest]
        proc = subprocess.run(cmd, env=env, capture_output=True,
                              timeout=timeout, check=False)
        return proc.returncode == 0 and Path(dest, ".git").exists()
    except Exception as e:
        get_logger().debug(f"existence_check: clone failed: {type(e).__name__}: {e}")
        return False


def _clone_repo_root(git_provider: Any) -> tuple[str | None, Any]:
    """Clone the PR repository shallowly → (root, cleanup).

    With ``existence_check_index_cache_ttl_seconds`` > 0 the clone is kept
    under the shared cache dir (keyed by credential-free URL + branch) and
    reused while fresh — cleanup is then a no-op. TTL=0 keeps the old
    mkdtemp + delete-after-use behaviour. User-provided checkouts are never
    routed through this path.
    """
    clone_url = _clone_url_for(git_provider)
    if not clone_url:
        return None, None
    try:
        timeout = _setting_int(get_settings().pr_reviewer, SETTING_CLONE_TIMEOUT,
                               DEFAULT_CLONE_TIMEOUT_SECONDS) or DEFAULT_CLONE_TIMEOUT_SECONDS
    except Exception:
        timeout = DEFAULT_CLONE_TIMEOUT_SECONDS
    branch = None
    try:
        candidate = git_provider.get_pr_branch()
        if isinstance(candidate, str) and candidate:
            branch = candidate
    except Exception:
        branch = None

    try:
        ttl = _index_cache_ttl()
    except Exception:
        ttl = DEFAULT_INDEX_CACHE_TTL_SECONDS

    # (branch, cache_dir) attempts: PR head branch first, then the default
    # branch — the PR head may be a fork branch absent from the base remote.
    attempts: list[tuple[str | None, Path | None]] = []
    for br in (branch, None):
        if any(b == br for b, _ in attempts):
            continue
        attempts.append((br, _clone_cache_dir(clone_url, br) if ttl > 0 else None))

    for _, cache_dir in attempts:
        if cache_dir is not None and _clone_cache_fresh(cache_dir, ttl):
            get_logger().debug("existence_check: reusing cached repository clone")
            return str(cache_dir), lambda: None

    for br, cache_dir in attempts:
        keep = cache_dir is not None
        if keep:
            shutil.rmtree(cache_dir, ignore_errors=True)
            dest = str(cache_dir)
            Path(dest).mkdir(parents=True, exist_ok=True)
        else:
            dest = tempfile.mkdtemp(prefix="pr_agent_existscheck_")
        try:
            if _git_clone(clone_url, dest, br, timeout):
                if keep:
                    try:
                        (Path(dest) / "clone.json").write_text(
                            json.dumps({"ts": time.time(), "branch": br}),
                            encoding="utf-8")
                    except Exception:
                        pass
                    _prune_cache_root(ttl)
                    return dest, lambda: None
                return dest, lambda: shutil.rmtree(dest, ignore_errors=True)
        except Exception as e:
            get_logger().warning(f"existence_check: repository clone failed: {type(e).__name__}")
        shutil.rmtree(dest, ignore_errors=True)

    return None, None


def resolve_repo_root(git_provider: Any) -> tuple[str | None, Any]:
    """Return ``(root_path, cleanup)``; cleanup removes a cloned tempdir and
    is a no-op for pre-existing checkouts. ``(None, None)`` when unavailable."""
    local = _provider_repo_path(git_provider)
    if local:
        return local, lambda: None
    return _clone_repo_root(git_provider)


def apply_existence_check(data: dict, git_provider: Any) -> dict:
    """Run post-review claim verification + pre-review miss injection.

    Mutates ``data['review']['key_issues_to_review']`` in place. Returns a
    stats dict for logging. Never raises.
    """
    stats = {"skipped": False, "pre_findings": 0, "post_verified": 0,
             "post_dropped": 0, "post_uncertain": 0}
    try:
        if not is_enabled(getattr(get_settings(), "pr_reviewer", {})):
            stats["skipped"] = True
            return stats
        review = data.get("review") if isinstance(data, dict) else None
        if not isinstance(review, dict):
            stats["skipped"] = True
            return stats
        issues = review.get("key_issues_to_review")
        if issues is not None and not isinstance(issues, list):
            issues = None

        root, cleanup = resolve_repo_root(git_provider)
        if root is None:
            stats["skipped"] = True
            get_logger().info("existence_check: no repository view; skipped")
            return stats
        try:
            index = _RepoIndex(root, cache_root=_index_cache_root())

            # --- post-review verification of LLM findings -----------------
            if issues:
                try:
                    verdicts = verify_finding_claims(issues, repo_root=index)
                except Exception as e:
                    get_logger().debug(f"existence_check: claim verify failed: {e}")
                    verdicts = []
                drop_indices = set()
                try:
                    annotate = _setting_bool(
                        get_settings().pr_reviewer, SETTING_ANNOTATE_UNCERTAIN, False)
                except Exception:
                    annotate = False
                for v in verdicts:
                    idx = v.get("index")
                    if not isinstance(idx, int) or idx < 0 or idx >= len(issues):
                        continue
                    issue = issues[idx]
                    if not isinstance(issue, dict):
                        continue
                    verdict = v.get("verdict")
                    issue["existence_check"] = {
                        "status": verdict, "target": v.get("target"), "detail": v.get("detail")}
                    if verdict == _VERDICT_DROPPED:
                        drop_indices.add(idx)
                        stats["post_dropped"] += 1
                    elif verdict == _VERDICT_VERIFIED:
                        stats["post_verified"] += 1
                    else:
                        stats["post_uncertain"] += 1
                        if annotate and isinstance(issue.get("issue_content"), str):
                            issue["issue_content"] += (
                                "\n\n*(Automated existence check could not verify this claim.)*")
                if drop_indices:
                    review["key_issues_to_review"] = [
                        issue for i, issue in enumerate(issues) if i not in drop_indices]
                    issues = review["key_issues_to_review"]
                    get_logger().info(
                        "existence_check dropped refuted findings",
                        artifact={"dropped": len(drop_indices)})

            # --- pre-review deterministic miss injection ------------------
            try:
                diff_files = git_provider.get_diff_files()
            except Exception as e:
                get_logger().debug(f"existence_check: get_diff_files failed: {e}")
                diff_files = []
            new_findings = _check_with_index(diff_files or [], index)
            if new_findings:
                issues = issues if isinstance(issues, list) else []
                existing = {
                    (str(i.get("relevant_file") or ""), str(i.get("start_line") or ""),
                     str(i.get("issue_header") or i.get("issue_content") or "")[:40])
                    for i in issues if isinstance(i, dict)
                }
                added = 0
                injected_sigs: set[tuple[str, str]] = set()
                for f in new_findings:
                    key = (f["relevant_file"], str(f["start_line"]),
                           str(f.get("issue_header") or f.get("issue_content") or "")[:40])
                    if key in existing:
                        continue
                    # Collapse per-line repeats of the same deterministic check
                    # on the same file into a single finding.
                    sig = (str(f.get("issue_header") or ""), f["relevant_file"],
                           str(f.get("issue_content") or "")[:60])
                    if sig in injected_sigs:
                        continue
                    injected_sigs.add(sig)
                    existing.add(key)
                    issues.append(f)
                    added += 1
                if added:
                    review["key_issues_to_review"] = issues
                    stats["pre_findings"] = added
                    get_logger().info(
                        "existence_check injected missing-reference findings",
                        artifact={"count": added})
        finally:
            try:
                index.save_cache()
            except Exception:
                pass
            try:
                cleanup()
            except Exception:
                pass
        return stats
    except Exception as e:
        get_logger().warning(
            f"existence_check skipped after an unexpected error: {type(e).__name__}: {e}")
        stats["skipped"] = True
        return stats

# Re-exports kept importable from this module's namespace.
from .existence_context_checks import (  # noqa: F401
    _check_model_context,
    _check_route_context,
    _repo_context_config,
    _resolve_model_file,
)
from .existence_repo_index import _git_out  # noqa: F401
from .existence_rules import (  # noqa: F401
    COLUMN_FINDING_HEADER,
    DEFAULT_MAX_FINDINGS,
    GIT_TIMEOUT_SECONDS,
    ROUTE_FINDING_HEADER,
    SETTING_COLUMN_CHECK,
    SETTING_CONTEXT_MAX_REFS,
    SETTING_INDEX_CACHE_TTL,
    SETTING_RETURN_SHAPE_CHECK,
    SETTING_ROUTE_CHECK,
    SHAPE_FINDING_HEADER,
    _INDEX_CACHE_DIRNAME,
    _Reference,
    _extract_php_use_aliases,
    _short_name,
)
from .existence_index_cache import _strip_url_credentials  # noqa: F401
