"""Probe round 2: raw-shape timing on candidate models.

Tiny prompt, max_tokens=800 so reasoning models can finish reasoning AND
emit content. Dumps finish_reason, usage, content/reasoning lengths.
Usage: python tmp/probe_models2.py [model ...]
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

PROMPT = (
    "Review this tiny diff for workflow bugs.\n"
    "diff --git a/app.py b/app.py\n"
    "@@ def save(user):\n"
    "-    db.write(user.name)\n"
    "+    db.write(user.name.upper())\n\n"
    "Return ONLY YAML: review:\\n  key_issues_to_review: []\n"
)


def probe(model: str, extra: dict | None = None, timeout: float = 90.0) -> dict:
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": "You are a terse code reviewer. Output YAML only."},
            {"role": "user", "content": PROMPT},
        ],
        "temperature": 0,
        "max_tokens": 800,
    }
    if extra:
        payload.update(extra)
    t0 = time.monotonic()
    try:
        resp = requests.post(URL, json=payload,
                             headers={"Authorization": f"Bearer {KEY}"},
                             timeout=timeout)
        elapsed = round(time.monotonic() - t0, 1)
        text = resp.text
        try:
            data = json.JSONDecoder().raw_decode(text.lstrip())[0]
        except Exception:
            data = {"_raw_head": text[:300]}
        ch = (data.get("choices") or [{}])[0]
        msg = ch.get("message") or {}
        usage = data.get("usage") or {}
        return {
            "model": model, "extra": extra, "status": resp.status_code,
            "elapsed_s": elapsed,
            "finish_reason": ch.get("finish_reason"),
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
            "reasoning_tokens": (usage.get("completion_tokens_details") or {}).get("reasoning_tokens"),
            "content_len": len(msg.get("content") or ""),
            "reasoning_len": len(msg.get("reasoning_content") or ""),
            "content_head": (msg.get("content") or "")[:100].replace("\n", " "),
        }
    except Exception as e:
        return {"model": model, "extra": extra, "status": None,
                "elapsed_s": round(time.monotonic() - t0, 1),
                "error": f"{type(e).__name__}: {e}"}


if __name__ == "__main__":
    targets = sys.argv[1:] or []
    results = [probe(m) for m in targets]
    for r in results:
        print(json.dumps(r), flush=True)
    out = Path(__file__).parent / "probe_models2_out.json"
    prev = json.loads(out.read_text()) if out.exists() else []
    out.write_text(json.dumps(prev + results, indent=2))
