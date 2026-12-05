"""Probe 9Router candidate models for business_logic_pass viability.

Sends a medium-size prompt (~5k tokens filler + task) to each candidate and
records wall-clock latency. Usage: python tmp/probe_models.py [model ...]
"""
import json
import sys
import time
import tomllib
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
with open(ROOT / ".secrets.toml", "rb") as fh:
    cfg = tomllib.load(fh)
openai_cfg = cfg["openai"]
URL = openai_cfg["api_base"].rstrip("/") + "/chat/completions"
KEY = openai_cfg["key"]

MODELS = [
    "tokenrouter/deepseek/deepseek-v4.1-flash-1017-free",
    "openrouter/nvidia/nemotron-3.5-lightning:free",
    "openrouter/google/gemma-4-26b-a4b-it:free",
    "openrouter/google/gemma-4-31b-it:free",
    "openrouter/baidu/ernie-5.5-flash-preview:free",
]

# ~20k chars of filler ~= 5k tokens of medium prompt
_FILLER = (
    "def process_item(item, ctx):\n"
    "    # deterministic batch processor with pagination state\n"
    "    result = ctx.accumulator.get(item.key, 0)\n"
    "    if item.flag and ctx.enabled:\n"
    "        result += item.weight * ctx.factor\n"
    "    ctx.seen.add(item.id)\n"
    "    return result\n\n"
) * 300  # ~21k chars

PROMPT = (
    "You are reviewing a diff for workflow-level defects. Below is repo context filler.\n"
    "======\n" + _FILLER + "\n======\n\n"
    "Return ONLY a YAML object: review:\\n  key_issues_to_review: []  (empty list is fine).\n"
)


def probe(model: str, timeout: float = 150.0) -> dict:
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": "You are a terse code reviewer. Output YAML only."},
            {"role": "user", "content": PROMPT},
        ],
        "temperature": 0,
        "max_tokens": 300,
    }
    t0 = time.monotonic()
    try:
        resp = requests.post(
            URL, json=payload,
            headers={"Authorization": f"Bearer {KEY}"},
            timeout=timeout,
        )
        elapsed = time.monotonic() - t0
        body = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
        usage = body.get("usage") or {}
        content = ""
        try:
            content = body["choices"][0]["message"]["content"] or ""
        except Exception:
            pass
        return {
            "model": model, "status": resp.status_code, "elapsed_s": round(elapsed, 1),
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
            "content_head": content[:80].replace("\n", " "),
            "error": None if resp.ok else resp.text[:200],
        }
    except Exception as e:
        return {"model": model, "status": None,
                "elapsed_s": round(time.monotonic() - t0, 1),
                "error": f"{type(e).__name__}: {e}"}


if __name__ == "__main__":
    targets = sys.argv[1:] or MODELS
    results = []
    for m in targets:
        r = probe(m)
        results.append(r)
        print(json.dumps(r), flush=True)
    out = Path(__file__).parent / "probe_models_out.json"
    out.write_text(json.dumps(results, indent=2))
    print("wrote", out)
