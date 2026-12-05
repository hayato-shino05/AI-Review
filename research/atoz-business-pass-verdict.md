# Business-logic pass re-enable verdict (P2-1)

Date: 2026-12-05. Scope: `pr_agent/algo/business_logic_review.py` second pass on the
9Router free tier (`http://127.0.0.1:20128/v1`, OpenAI-compatible).

## Verdict: VIABLE — re-enable with `nemotron-3.5-lightning`

A faster free model exists. `openrouter/nvidia/nemotron-3.5-lightning:free`
completes a ~18k-token pass-shaped prompt (the size that timed out at 300s on the
primary) in **~10s**, and in **~1.7s** when `reasoning_effort=none` is sent. No code
change is required — the pass already supports a dedicated model, chunking, and
per-call timeout.

## Timing evidence (direct gateway probes, tmp/probe_models*.py)

| Model | Prompt | Result | Wall time |
|---|---|---|---|
| `openrouter/nvidia/nemotron-3.5-lightning:free` | ~18k tok in / review task | 200, valid YAML, finish=stop (1492 completion tok, 1449 reasoning) | **10.1s** |
| same + `reasoning_effort:"none"` | ~18k tok in | 200, valid YAML, 0 reasoning tokens | **1.7s** |
| `tokenrouter/deepseek/deepseek-v4.1-flash-1017-free` (primary) | tiny (~100 tok) | 200, valid YAML | 19.3s |
| `tokenrouter/deepseek/...flash` | ~14k tok filler | 200 but `content=""` — all 300 max_tokens burned on reasoning | 12.4s (truncated) |
| `openrouter/google/gemma-4-26b-a4b-it:free` | ~14k tok | ReadTimeout @150s | >150s |
| `openrouter/google/gemma-4-26b-a4b-it:free` | tiny (~80 tok) | ReadTimeout @90s | >90s (provider saturated) |
| `openrouter/google/gemma-4-31b-it:free` | ~14k tok | ReadTimeout @150s | >150s |
| `openrouter/baidu/ernie-5.5-flash-preview:free` | ~14k tok | ReadTimeout @150s | >150s |
| `openrouter/baidu/ernie-5.5-flash-preview:free` | tiny | ReadTimeout @90s | >90s |
| `openrouter/nvidia/nemotron-3.5-lightning:free` | ~14k tok, max_tokens=2500 | 200, finish=length, content empty (reasoning ate budget) | 22.8s |

Prior benchmark (research/benchmark-p3-final.md round 4): deepseek-v4.1-flash timed
out at 300s on the real pass prompt — reproduced direction here: it is a reasoning
model whose decode is slow enough that medium-effort reasoning on a ~15k-token
prompt blows the budget.

### Why lightning works where others don't

- It is a reasoning model too, but decode is ~110–130 tok/s (800 reasoning tokens
  in 6.1s on a tiny prompt) vs deepseek's effective ~25 tok/s on the same shape.
- Prefill is fast: 17,788 prompt tokens processed within the 10.1s total.
- Without a `max_tokens` cap the server emits `content` after reasoning
  (finish_reason=stop). NOTE: capping `max_tokens` too low (e.g. 2500) lets
  reasoning consume the whole budget → empty content. `chat_completion` does not
  set `max_tokens` (`openrouter.max_tokens=0`), so production is unaffected.
- `reasoning_effort="none"` is honored by the gateway and removes reasoning
  entirely (79 completion tokens, 1.7s). The pass does not send this parameter
  today; global `config.reasoning_effort="medium"` only reaches models litellm
  recognizes as reasoning-capable, so it is likely dropped for these custom
  endpoint IDs — either way the observed ~10s has huge margin under the 180s
  per-call cap.

## Re-enable path (runtime config — owned by parent, do NOT commit secrets)

In `.secrets.toml` under `[pr_reviewer]` (or env `SHINO_BUSINESS_LOGIC_PASS=1`
for a one-off):

```toml
[pr_reviewer]
business_logic_pass_enabled = true
# optional override; configuration.toml now defaults to the verified model:
business_logic_pass_model = "openai/openrouter/nvidia/nemotron-3.5-lightning:free"
business_logic_pass_timeout_seconds = 180
```

The `openai/` provider prefix is required — LiteLLM routes it to the custom
`api_base` in `[openai]` (same convention as `config.model` /
`config.fallback_models` in `.secrets.toml`).

Already landed in this change:

- `pr_agent/settings/configuration.toml`: `business_logic_pass_model` now defaults
  to the verified lightning model (was `""` → resolved to `model_weak` →
  `config.model` = slow deepseek), timeout default lowered 400→180 (observed
  pass latency ~10–25s; 180s still leaves 7× headroom per chunk), comments record
  the evidence. `business_logic_pass_enabled` stays `false` — flipping it is a
  runtime/ops decision after a recall spot-check.
- `tests/business_logic_pass_model_test.py`: pins `_resolve_model` precedence
  (explicit arg > `business_logic_pass_model` > `model_weak`).

## Residual risks / what would unblock further

- Recall is unverified on the real pipeline: P2-1 acceptance wants ≥1 seeded
  business-flow catch on the corpus without FP increase. Lightning is a smaller
  model than deepseek-v4.1-flash; run one `/review` with the pass enabled on a
  known business-flow PR (#271-style) before making it default-on.
- Provider queue variance: gemma/ernie timed out even on tiny prompts during the
  probe window, so free-tier capacity is bursty. Lightning answered every probe,
  but a saturated window could still push a chunk past 180s — the pass fails open
  (returns no findings, never blocks the review), so worst case is wasted latency,
  not a broken review.
- If lightning degrades: paid fallback is the original recommendation — any
  non-reasoning or fast-reasoning paid model under ~$0.10/Mtok removes the
  constraint entirely; the config keys above need no code change.

## Production evidence update (2026-12-05, codegrove#115 live run)

The lightning recommendation did NOT survive real workloads. Probe inputs were
~14–18k tokens; the real codegrove diff chunk exceeded that and the call hit
the 180s wall-clock cap: `Business-logic pass chunk failed; continuing ...
TimeoutError` → `failed open: all 1 chunk call(s) failed`. Review itself was
unaffected (fail-open verified end-to-end).

Resolution: `business_logic_pass_model` now points at the proven primary
`openai/tokenrouter/deepseek/deepseek-v4.1-flash-1017-free` with
`business_logic_pass_timeout_seconds=240` in `.secrets.toml` (local override,
not committed). Lesson: free-tier latency probes on small prompts do not
predict large-diff behavior; reasoning models decode too slowly when the
prompt + reasoning budget exceeds ~30k tokens.

## Final verdict (2026-12-05): NOT VIABLE on free tier — disabled

Four consecutive production attempts on codegrove#115 all hit the per-chunk
wall-clock cap (elapsed_s=240.0 each): lightning@180s, deepseek-primary@240s
(twice, before and after the chunk-ceiling fix), mimo-v2.6-flash@240s. Direct
gateway probes the same day: deepseek answered a minimal pass prompt in
~90-105s; mimo in 73s; ernie/gemma/oclocal-deepseek all timed out >75s.

Root cause is decode latency, not prompt size: stats showed diff_tokens=2780
(tiny) yet every call exceeded 240s — free-tier reasoning models cannot serve
a ~12k-token structured pass inside the timeout, and provider congestion is
bursty (3/4 probe candidates dead at probe time). Each failed attempt also
burns the full timeout of dead latency per review.

Resolution: `business_logic_pass_enabled=false` in `.secrets.toml` (local,
uncommitted). Shipped improvements remain for a future paid/fast model:
`business_logic_pass_max_chunk_tokens` ceiling (default 12000), pass stats in
the failure log, +2 tests. Re-enable requires a model that answers a ~12k
token YAML prompt in <60s — none on the current 9Router free tier qualifies.
