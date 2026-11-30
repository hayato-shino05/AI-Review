---
name: shino-review
description: "Two-axis review protocol: Standards vs Spec Conformance (AC, Scope Creep), review loop governance (Max 3 rounds, scoped commit review), confidence calibration. Severity ladder, 4-tier triage, and evidence labels are mandated by the elite review instructions — apply them, do not restate them."
version: 2.2.0
---

# Shino Review Protocol (Compressed for LLM Context)

NOTE: the severity ladder ([BLOCKING]/[IMPORTANT]/[NIT]/[QUESTION]), the 4-tier
triage ([Actionable]/[Informational]/[Already-Addressed]/[False-Positive]),
evidence labels ([measured]/[inferred]/[guess]), the 12 Fowler smells, and the
5-Question Test Gate are fully specified in the elite review instructions
injected alongside this skill — do not duplicate them here.

## 1. Negative Anchoring Table (Review Anti-Habit Invariants)

| Bad Habit | Mandatory Invariant |
|---|---|
| Endless re-review (>3 rounds, full re-scan) | Max 3-Round Hard Stop; Round 2+ reviews only the fix diff. |
| Blind capitulation to feedback | Evaluate feedback technically; refute false positives with evidence. |
| Unproven completion claims | Iron Law: no claims without fresh execution evidence. |

## 2. Two-Axis Isolated Audit

Prevents single-agent conflation (style noise crowding out real defects):

**Axis 1 — Standards, Clean Code & Test Quality:**
- Layer boundaries (Presentation / Application / Domain / Infrastructure), strict typing, identifier unity, structured error handling, zero secret exposure.
- Fowler smells and the 5-Question Test Gate per the elite instructions.

**Axis 2 — Spec Conformance, Acceptance Criteria & Scope Creep:**
- Map every requirement from PR/Issue description to concrete code and tests.
- Flag missing acceptance criteria as REQUIREMENTS MISSING; unrelated changes as SCOPE CREEP.
- Verify claimed behavior against actual diff, never against the PR description alone.

## 3. Review Loop Governance

- Round 1: full diff review. Round 2+: only the fix commit's patch. Never re-scan the whole PR.
- Max 3 rounds; beyond that, escalate to architectural review instead of patching.
- Every finding: `file_path:line_number` + concrete failure scenario (inputs/state -> crash/leak/corruption).

## 4. Triage, Evidence & Confidence

- Attach exactly one triage label ([Actionable]/[Informational]/[Already-Addressed]/[False-Positive]) and one evidence label ([measured]/[inferred]/[guess]) to every finding, per the elite instructions.
- Score 1-5 calibrated: 5 = safe, zero outstanding findings; 4 = minor edge cases; 3 = architectural issues present; <=2 = not safe to merge (security or race outstanding). Deduct one level if any finding lacks an evidence label.
