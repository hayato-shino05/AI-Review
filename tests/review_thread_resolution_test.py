"""Unit tests for fixed-finding review-thread resolution (P0-5).

Run:  PYTHONPATH=<repo-root> python -m pytest tests/review_thread_resolution_test.py -v

GraphQL is stubbed — no network.
"""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

from pr_agent.git_providers.github_provider import GithubProvider  # noqa: E402
from pr_agent.tools.pr_reviewer import (  # noqa: E402
    PRReviewer,
    _thread_matches_finding,
)


FINDING = {
    "finding_id": "abcdef123456",
    "state": "RESOLVED",
    "path": "src/app.py",
    "body": "**Possible Issue**\n\nThis looks wrong.",
    "line_start": 10,
    "line_end": 12,
}

THREAD_BODY = (
    '<a href="#"><img alt="P1" src="x.svg" align="top"></a> '
    "**Possible Issue**\n\nsome formatted content\n\n"
    "<details><summary>Prompt To Fix With AI</summary>\n\nComment:\n"
    "**Possible Issue**\n\nsome formatted content\n\n</details>"
)


def _thread(**overrides):
    thread = {
        "thread_id": "PRRT_1",
        "database_id": 111,
        "path": "src/app.py",
        "start_line": 10,
        "end_line": 12,
        "body": THREAD_BODY,
    }
    thread.update(overrides)
    return thread


class TestThreadMatchesFinding:
    def test_marker_match(self):
        body = THREAD_BODY + "\n<!-- pr-agent-finding: abcdef123456 -->"
        assert _thread_matches_finding(_thread(body=body), FINDING)

    def test_marker_other_finding_disqualifies_thread(self):
        # A thread stamped for a different finding must never fall through to
        # the heuristic: with generic headers it could resolve the wrong
        # still-open finding.
        body = THREAD_BODY + "\n<!-- pr-agent-finding: 000000000000 -->"
        assert not _thread_matches_finding(_thread(body=body), FINDING)

    def test_marker_mismatch_without_finding_id_still_rejected(self):
        finding = {k: v for k, v in FINDING.items() if k != "finding_id"}
        body = THREAD_BODY + "\n<!-- pr-agent-finding: 000000000000 -->"
        assert not _thread_matches_finding(_thread(body=body), finding)

    def test_heuristic_match(self):
        assert _thread_matches_finding(_thread(), FINDING)

    def test_wrong_path_rejected(self):
        assert not _thread_matches_finding(_thread(path="src/other.py"), FINDING)

    def test_wrong_header_rejected(self):
        body = THREAD_BODY.replace("**Possible Issue**", "**Different Issue**")
        assert not _thread_matches_finding(_thread(body=body), FINDING)

    def test_far_apart_lines_rejected(self):
        assert not _thread_matches_finding(_thread(start_line=100, end_line=105), FINDING)

    def test_line_drift_within_tolerance(self):
        assert _thread_matches_finding(_thread(start_line=9, end_line=13), FINDING)

    def test_no_lines_falls_back_to_file_and_header(self):
        finding = {k: v for k, v in FINDING.items() if not k.startswith("line_")}
        assert _thread_matches_finding(_thread(), finding)

    def test_missing_body_rejected(self):
        assert not _thread_matches_finding(_thread(body=""), FINDING)


def _provider_with_graphql(responses):
    """GithubProvider with _post_graphql stubbed; records mutation calls."""
    provider = GithubProvider.__new__(GithubProvider)
    calls = []

    def fake_post_graphql(query):
        calls.append(query)
        return responses.pop(0) if responses else (200, {}, '{"data": {}}')

    provider._post_graphql = fake_post_graphql
    provider._graphql_calls = calls
    return provider


def _ok_response(ids):
    data = {f"t{i}": {"thread": {"isResolved": True}} for i in range(len(ids))}
    return (200, {}, json.dumps({"data": data}))


class TestResolveReviewThreads:
    def test_single_batch_resolves_all(self):
        provider = _provider_with_graphql([_ok_response(["a", "b"])])
        assert provider.resolve_review_threads(["a", "b"], max_threads=20) == 2
        assert len(provider._graphql_calls) == 1
        assert "resolveReviewThread" in provider._graphql_calls[0]
        assert 'threadId: "a"' in provider._graphql_calls[0]

    def test_batches_of_twenty(self):
        ids = [f"t{i}" for i in range(45)]
        provider = _provider_with_graphql([_ok_response(ids[i:i + 20]) for i in (0, 20, 40)])
        assert provider.resolve_review_threads(ids, max_threads=45) == 45
        assert len(provider._graphql_calls) == 3
        # aliases restart per batch
        assert "t19: resolveReviewThread" in provider._graphql_calls[0]
        assert "t0: resolveReviewThread" in provider._graphql_calls[1]
        assert "t4: resolveReviewThread" in provider._graphql_calls[2]

    def test_dedup_and_cap(self):
        provider = _provider_with_graphql([_ok_response(["a", "b"])])
        assert provider.resolve_review_threads(["a", "a", "b", "c"], max_threads=2) == 2
        query = provider._graphql_calls[0]
        assert '"a"' in query and '"b"' in query and '"c"' not in query

    def test_partial_resolution_counts_only_confirmed(self):
        provider = _provider_with_graphql([(
            200, {},
            json.dumps({"data": {
                "t0": {"thread": {"isResolved": True}},
                "t1": {"thread": {"isResolved": False}},
                "t2": None,
            }}),
        )])
        assert provider.resolve_review_threads(["a", "b", "c"], max_threads=20) == 1

    def test_graphql_errors_do_not_raise(self):
        provider = _provider_with_graphql([(
            200, {}, json.dumps({"errors": [{"message": "bad"}], "data": {}}))])
        assert provider.resolve_review_threads(["a"], max_threads=20) == 0

    def test_request_failure_does_not_raise(self):
        provider = GithubProvider.__new__(GithubProvider)

        def boom(query):
            raise RuntimeError("network")

        provider._post_graphql = boom
        assert provider.resolve_review_threads(["a"], max_threads=20) == 0

    def test_malformed_body_does_not_raise(self):
        provider = _provider_with_graphql([(200, {}, "not json")])
        assert provider.resolve_review_threads(["a"], max_threads=20) == 0

    def test_empty_and_bad_max(self):
        provider = _provider_with_graphql([])
        assert provider.resolve_review_threads([], max_threads=20) == 0
        assert provider.resolve_review_threads(["a"], max_threads=0) == 0
        assert provider.resolve_review_threads(["a"], max_threads="junk") == 0
        assert provider._graphql_calls == []


def _thread_node(thread_id, *, resolved=False, author="bot[bot]", body=THREAD_BODY,
                 path="src/app.py", start=10, end=12):
    return {
        "id": thread_id,
        "isResolved": resolved,
        "comments": {"nodes": [{
            "id": "c1", "databaseId": 1, "path": path,
            "line": end, "originalLine": end,
            "startLine": start, "originalStartLine": start,
            "body": body, "author": {"login": author},
        }]},
    }


class TestIterAgentReviewThreadRoots:
    def _provider(self, nodes, login="bot[bot]"):
        provider = GithubProvider.__new__(GithubProvider)
        provider._agent_login = lambda: login
        provider._deployment_type = lambda: "app"
        provider._review_thread_nodes = lambda **kwargs: iter(nodes)
        return provider

    def test_yields_only_agent_key_issue_threads(self):
        nodes = [
            _thread_node("PRRT_agent"),
            _thread_node("PRRT_human", author="alice"),
            _thread_node("PRRT_resolved", resolved=True),
            _thread_node("PRRT_other", body="a normal review comment"),
            _thread_node("PRRT_nobody", author=""),
        ]
        provider = self._provider(nodes)
        result = list(provider.iter_agent_review_thread_roots())
        assert [t["thread_id"] for t in result] == ["PRRT_agent"]
        assert result[0]["path"] == "src/app.py"
        assert result[0]["start_line"] == 10
        assert result[0]["end_line"] == 12

    def test_no_agent_login_yields_nothing(self):
        provider = self._provider([_thread_node("PRRT_1")], login="")
        assert list(provider.iter_agent_review_thread_roots()) == []

    def test_node_failure_is_swallowed(self):
        provider = GithubProvider.__new__(GithubProvider)
        provider._agent_login = lambda: "bot[bot]"
        provider._deployment_type = lambda: "app"

        def boom(**kwargs):
            raise RuntimeError("graphql down")

        provider._review_thread_nodes = boom
        assert list(provider.iter_agent_review_thread_roots()) == []


class _StateResult:
    def __init__(self, resolved_ids, findings):
        self.resolved_ids = resolved_ids
        self.state = {"findings": findings}


class TestResolveFixedFindingThreads:
    def _reviewer(self, threads, resolved_count=2):
        reviewer = PRReviewer.__new__(PRReviewer)
        resolved_calls = []

        class _Provider:
            def iter_agent_review_thread_roots(self):
                return iter(threads)

            def resolve_review_threads(self, ids, max_threads=20):
                resolved_calls.append((list(ids), max_threads))
                return min(len(ids), resolved_count)

        reviewer.git_provider = _Provider()
        reviewer.vars = {}
        state = _StateResult(
            resolved_ids=["abcdef123456"],
            findings=[dict(FINDING)],
        )
        return reviewer, state, resolved_calls

    def test_resolves_matched_threads(self):
        reviewer, state, calls = self._reviewer([_thread()])
        reviewer._resolve_fixed_finding_threads(state)
        assert calls == [(["PRRT_1"], 20)]

    def test_no_resolved_ids_is_noop(self):
        reviewer, state, calls = self._reviewer([_thread()])
        state.resolved_ids = ()
        reviewer._resolve_fixed_finding_threads(state)
        assert calls == []

    def test_unmatched_threads_not_resolved(self):
        reviewer, state, calls = self._reviewer([_thread(path="other/file.py")])
        reviewer._resolve_fixed_finding_threads(state)
        assert calls == []

    def test_cap_limits_matches(self):
        threads = [_thread(thread_id=f"PRRT_{i}", database_id=i) for i in range(30)]
        reviewer, state, calls = self._reviewer(threads)
        reviewer._resolve_fixed_finding_threads(state)
        assert len(calls[0][0]) == 20  # default max
        assert calls[0][1] == 20

    def test_provider_without_capability_is_noop(self):
        reviewer = PRReviewer.__new__(PRReviewer)
        reviewer.git_provider = SimpleNamespace()
        reviewer.vars = {}
        state = _StateResult(["abcdef123456"], [dict(FINDING)])
        reviewer._resolve_fixed_finding_threads(state)  # must not raise

    def test_failure_never_raises(self):
        reviewer = PRReviewer.__new__(PRReviewer)

        class _BadProvider:
            def iter_agent_review_thread_roots(self):
                raise RuntimeError("boom")

            def resolve_review_threads(self, ids, max_threads=20):
                return 0

        reviewer.git_provider = _BadProvider()
        reviewer.vars = {}
        state = _StateResult(["abcdef123456"], [dict(FINDING)])
        reviewer._resolve_fixed_finding_threads(state)  # must not raise
