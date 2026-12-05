"""Unit tests for business_logic_review._resolve_model precedence.

The pass model decides whether the second pass fits the free-tier latency
budget (see research/atoz-business-pass-verdict.md): an explicit
``business_logic_pass_model`` must win over ``model_weak`` so ops can pin a
fast model without touching the shared weak-model slot.

Run:  PYTHONPATH=<repo-root> python -m pytest tests/business_logic_pass_model_test.py -v
"""
import sys
import types
from pathlib import Path

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

from pr_agent.algo import business_logic_review as blr  # noqa: E402


def test_explicit_model_arg_wins():
    assert blr._resolve_model({"business_logic_pass_model": "cfg-model"},
                              model="arg-model") == "arg-model"


def test_pass_model_beats_model_weak():
    config = {"business_logic_pass_model": "openai/openrouter/fast:free",
              "model_weak": "openai/openrouter/slow:free"}
    assert blr._resolve_model(config) == "openai/openrouter/fast:free"


def test_model_weak_used_when_pass_model_unset():
    config = {"business_logic_pass_model": "", "model_weak": "weak-model"}
    assert blr._resolve_model(config) == "weak-model"


def test_model_weak_used_when_pass_model_missing():
    config = {"model_weak": "weak-model"}
    assert blr._resolve_model(config) == "weak-model"


def test_attribute_style_config_supported():
    config = types.SimpleNamespace(
        business_logic_pass_model="attr-model", model_weak="weak-model",
        config=None)
    assert blr._resolve_model(config) == "attr-model"
