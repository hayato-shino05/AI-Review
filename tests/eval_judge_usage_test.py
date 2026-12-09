"""Unit tests for evals/judge.py token-usage reporting (real vs estimated)."""

import pytest

from evals import judge


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload
        self.status_code = 200
        self.text = ""

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


_JUDGE_JSON = (
    '{"accuracy": 5, "actionability": 5, "hallucination_penalty": 5, '
    '"overall": 5, "verdict": "PASS", "reason": "ok"}'
)


def _payload(usage_marker):
    data = {
        "choices": [{"message": {"content": _JUDGE_JSON}}],
    }
    if usage_marker != "absent":
        data["usage"] = usage_marker
    return data


@pytest.fixture
def fake_post(monkeypatch):
    """Route judge.judge's requests.post to a canned response."""
    holder = {}

    def install(payload):
        def fake_post(url, json=None, headers=None, timeout=None):
            holder["payload"] = json
            return _FakeResponse(payload)

        monkeypatch.setattr(judge.requests, "post", fake_post)
        return holder

    return install


class TestEstimateUsage:
    def test_flags_estimated_and_sums(self):
        u = judge._estimate_usage("a" * 400, "b" * 40)
        assert u["estimated"] is True
        assert u["prompt_tokens"] == 100
        assert u["completion_tokens"] == 10
        assert u["total_tokens"] == 110

    def test_empty_inputs_still_positive(self):
        u = judge._estimate_usage("", "")
        assert u["estimated"] is True
        assert u["prompt_tokens"] >= 1 and u["completion_tokens"] >= 1
        assert u["total_tokens"] == u["prompt_tokens"] + u["completion_tokens"]


class TestJudgeUsageFallback:
    def test_real_usage_passthrough_not_flagged(self, fake_post):
        fake_post(_payload({"prompt_tokens": 11, "completion_tokens": 7,
                            "total_tokens": 18}))
        result = judge.judge("gt", "review")
        assert result["_usage"] == {
            "prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}
        assert "estimated" not in result["_usage"]

    def test_missing_usage_falls_back_to_estimate(self, fake_post):
        fake_post(_payload("absent"))
        result = judge.judge("gt", "review")
        u = result["_usage"]
        assert u["estimated"] is True
        assert u["total_tokens"] == u["prompt_tokens"] + u["completion_tokens"]
        assert u["prompt_tokens"] > 0  # judge prompt is non-trivial

    def test_null_usage_also_estimated(self, fake_post):
        fake_post(_payload(None))
        result = judge.judge("gt", "review")
        assert result["_usage"]["estimated"] is True

    def test_non_dict_usage_estimated(self, fake_post):
        fake_post(_payload("not-a-dict"))
        result = judge.judge("gt", "review")
        assert result["_usage"]["estimated"] is True
