---
description: "Security hardening: OWASP, SQL injection prevention, RLS, token leakage, volatile publication mitigation"
priority: high
alwaysApply: true
name: "security-hardening"
---

# Security Hardening Skill

**Version:** 1.0.0 | **Source:** `C:\Users\ADMIN\.claude\rules\standards.md` + `C:\Users\ADMIN\.claude\rules\execution.md` | **Updated:** 2026-11-13

## Tổng quan

Skill này đóng gói các tiêu chuẩn bảo mật từ rules cốt lõi: OWASP practices, SQL injection prevention, Row-Level Security (RLS), volatile publication mitigation, token leakage prevention, và security boundaries.

---

## 1. Input Validation & Boundary Security (standards.md §7)

### Core Principle
**Validate user input, external API data, webhooks, environment config, uploads, và CLI arguments at their boundaries.**

### Validation Rules
| Boundary | Requirement |
|---|---|
| User input | Parse và validate at system boundary trước khi pass inward |
| External API data | Parse into typed trusted values; never trust raw payloads |
| Webhooks | Verify signatures, validate payload schema, check timestamps |
| Environment config | Typed config objects; avoid scattered raw env reads |
| Uploads | Validate file type, size, content; sanitize filenames |
| CLI arguments | Parse với schema validation; fail fast on invalid input |

### Type Safety at Boundaries (standards.md §1 Anti-Habit)
- **Cấm:** `any`, unchecked type casting, untyped boundary payloads
- **Bắt buộc:** `unknown` + schema parsing (Zod/Pydantic/type guards) into typed models
- **Rationale:** `any` disables static type verification, leaks unsafe values across layers, causes untraceable runtime crashes

---

## 2. SQL Injection Prevention (standards.md §7)

### Mandatory Practices
| Practice | Implementation |
|---|---|
| **Parameterized SQL** | Use parameterized queries hoặc safe ORM binding — KHÔNG BAO GIỜ string interpolation |
| **Safe ORM** | Use ORM binding methods; avoid raw SQL khi ORM sufficient |
| **Input sanitization** | Validate/sanitize all user inputs before database queries |
| **Least privilege** | Database connections use minimal required permissions |

### Anti-Patterns (CẤM)
```sql
-- CẤM: String interpolation
SELECT * FROM users WHERE email = '${userInput}';

-- CẤM: Concatenation
"SELECT * FROM users WHERE id = " + userId;

-- CHUẨN: Parameterized
SELECT * FROM users WHERE email = $1;  -- params: [userInput]
```

---

## 3. Row-Level Security (RLS) (standards.md §7.5 + Concurrency)

### When to Apply RLS
- Multi-tenant applications
- Data isolation between users/teams/organizations
- Compliance requirements (GDPR, HIPAA, etc.)

### Implementation Requirements
| Requirement | Detail |
|---|---|
| **Policy enforcement** | RLS policies enforced at database level, not application level only |
| **Context propagation** | Tenant/user context propagated via session variables (PostgreSQL `SET LOCAL`, MySQL `SET @`) |
| **Fail closed** | Default deny — no policy = no access |
| **Audit trail** | Log RLS policy evaluations for security monitoring |

### Concurrency & RLS (standards.md §7.5)
- **Shared mutable state = unsafe by default**
- **Check-then-act on shared data cần:** lock, transaction, atomic compare
- **Không assume single-threaded safety** across await/threads
- RLS policies must work correctly under concurrent access

---

## 4. Token Leakage Prevention (standards.md §7 + §7.1)

### Secrets & Credentials — NEVER EXPOSE
| Category | Where NOT to Log/Expose |
|---|---|
| Secrets | Logs, CI output, state, client bundles, snapshots, examples |
| Credentials | Any output visible to users or in version control |
| Tokens (JWT, API keys, session) | Logs, error messages, client-side storage without encryption |
| Stack traces | Production error responses to clients |
| PII | Logs, analytics, error reports, client bundles |
| Sensitive bodies | Request/response bodies containing secrets/PII |

### Token Handling Rules
| Rule | Requirement |
|---|---|
| **Storage** | Server-side or privileged-side only; client checks are UX hints only |
| **Authorization** | Authorize BEFORE reading sensitive data |
| **Fail closed** | Auth, permission, signing, encryption, policy checks must fail closed |
| **Rotation** | Implement token rotation for long-lived tokens |
| **Scope** | Minimal scope per token (principle of least privilege) |

### Logging Security (standards.md §7.1)
| Level | Usage |
|---|---|
| `error` | Failed operation needing attention |
| `warn` | Degraded/recoverable anomaly |
| `info`/`debug` | Normal flow — **KHÔNG log routine success as error** |
| **Correlation** | Include request/job/correlation id; keep fields structured and PII-free |

---

## 5. Volatile Publication Mitigation (standards.md §7.1 + §7.5)

### Definition
Volatile publication = publishing/deploying changes that can cause inconsistent state, race conditions, or security gaps during deployment window.

### Mitigation Strategies
| Strategy | Implementation |
|---|---|
| **Atomic deployments** | Blue-green, canary, or feature-flagged rollouts |
| **Backward-compatible migrations** | Expand → backfill → switch → drop (standards.md §7.5) |
| **Idempotent operations** | Payments, webhooks, job consumers need idempotency keys (standards.md §7.2) |
| **Zero-downtime migrations** | Expand/contract when zero-downtime matters |
| **Dual-path removal** | Temporary flags/dual code need owner and removal plan; no permanent parallel implementations |

### Deployment Security Gates
1. **Pre-deploy:** Run security scans, dependency audits
2. **Deploy:** Atomic, rollback-ready, with health checks
3. **Post-deploy:** Verify critical paths, monitor error rates
4. **Rollback:** Automated on anomaly detection

---

## 6. OWASP Top 10 Mitigation Mapping

| OWASP Category | Mitigation from Standards |
|---|---|
| **A01: Broken Access Control** | Fail closed auth (§7); authorize before read sensitive data; RLS policies |
| **A02: Cryptographic Failures** | No binary float for money (§7.4); proper encryption at rest/in transit |
| **A03: Injection** | Parameterized SQL (§2); validate at boundaries (§1); encode/sanitize output |
| **A04: Insecure Design** | Layer boundaries (§4); separation of concerns; threat modeling |
| **A05: Security Misconfiguration** | Typed config objects (§5); no hardcoded secrets; pin/lock deps (§7.5) |
| **A06: Vulnerable Components** | Prefer stdlib/existing libs (§7.5); pin/lock versions; no duplicate utility libs |
| **A07: Auth Failures** | Server-side auth (§7); fail closed; token rotation; minimal scope |
| **A08: Software Integrity** | Signed releases; dependency verification; CI/CD integrity |
| **A09: Logging Failures** | Structured logging (§7.1); correlation IDs; no secrets/PII in logs |
| **A10: SSRF** | Timeout external I/O (§7.2); validate URLs; allowlist destinations |

---

## 7. API Security (standards.md §7.3 + §7.1)

### Error Envelope (Unified Shape)
```json
{
  "code": "ERROR_CODE",
  "message": "User-safe actionable message",
  "details": { "field": "validation detail" }
}
```
- **Same API/service family uses ONE error envelope** — không invent new shape per handler
- **Client/user message safe and actionable**; stack, internals, secrets stay in logs only

### Breaking Change Protocol
- Version public APIs deliberately (URL, header, package major)
- **Breaking** = remove/rename field, change type/meaning, tighter validation, auth change rejecting prior clients
- **Prefer additive changes first**
- Breaking change requires: version bump/coordinated migration, update owned consumers, changelog note
- **Không silently change field names/semantics on existing version**

---

## 8. Concurrency Security (standards.md §7.5)

### Core Invariants
| Invariant | Implementation |
|---|---|
| **Shared mutable state = unsafe by default** | Treat all shared state as requiring protection |
| **Check-then-act needs** | Lock, transaction, or atomic compare |
| **No single-threaded assumption** | Across await/threads, race conditions possible |
| **Database-level locking** | Use `SELECT FOR UPDATE`, advisory locks, or RLS |

### Race Condition Prevention
- **Idempotency keys** for payments, webhooks, job consumers
- **Natural unique constraints** where possible
- **Explicit at-least-once handlers** that cannot double-charge/double-create
- **Document when write is not idempotent**

---

## 9. Output Encoding & XSS Prevention (standards.md §7)

### Rules
| Context | Encoding |
|---|---|
| HTML | HTML entity encoding |
| JavaScript | JS string encoding |
| CSS | CSS encoding |
| URL | URL encoding |
| SQL | Parameterized queries (not encoding) |

### `innerHTML` Usage
- **Chỉ dùng với context-appropriate sanitization**
- Prefer `textContent` hoặc framework-safe binding
- Sanitize với DOMPurify hoặc equivalent khi bắt buộc

---

## 10. Security Review Checklist (Consolidated)

### Pre-Code Review
- [ ] Input validation at all boundaries (user, API, webhook, config, upload, CLI)
- [ ] Parameterized SQL / safe ORM — no string interpolation
- [ ] RLS policies enforced at DB level for multi-tenant data
- [ ] No secrets/tokens/PII in logs, CI output, client bundles, snapshots
- [ ] Typed config objects; no scattered raw env reads
- [ ] Server-side authorization; fail closed for auth/permission/signing/encryption/policy
- [ ] Timeouts on external I/O; no unbounded hangs
- [ ] Idempotency keys for payments/webhooks/jobs
- [ ] Atomic deployments with rollback capability
- [ ] Error envelope unified shape; user-safe messages

### During Code Review (4 Golden Rules from execution.md §8)
1. **Max 3 Rounds** — Hard stop; transition to Architectural Redirection
2. **Scoped Review** — Round 2+ only fix diff, not whole PR
3. **Pattern Grouping** — Group by category; cite `file_path:line_number`
4. **No Re-flagging** — Frozen Contract; settled issues not re-raised

### Security-Specific Review Focus
- [ ] **Injection vectors:** SQL, NoSQL, LDAP, XPath, command injection
- [ ] **Auth bypass:** Missing checks, privilege escalation, token leakage
- [ ] **Data exposure:** PII in logs, error messages, client bundles
- [ ] **Race conditions:** Check-then-act without locks, missing idempotency
- [ ] **Dependency risk:** Unpinned versions, duplicate utility libs, known CVEs
- [ ] **Migration safety:** Backward-compatible, expandable, no silent destructive

---

## 11. Evidence-Labeling for Security Claims (CLAUDE.md Mandate)

**ALL security claims MUST carry evidence labels:**

| Label | When to Use | Example |
|---|---|---|
| `[measured]` | Empirical: SAST scan results, pen-test findings, load test with auth bypass | `[measured] SAST scan: 0 critical, 2 high (CVE-2024-xxxx)` |
| `[inferred]` | Code-graph deduction: call paths to sensitive data, missing auth checks | `[inferred] CodeGraph shows 3 callers bypassing auth middleware` |
| `[guess]` | Unverified hypothesis: potential risk, needs verification | `[guess] RLS may not cover cross-tenant queries — assume risk, verify with `impact` |

**Virtual DONE without `[measured]` proof = STRICTLY BANNED.**

---

## 12. Execution Contracts for Security Work (execution.md §1.2)

| Request Class | Security Application |
|---|---|
| `DEBUG` | Security incident: reproduce → isolate root cause → minimal fix → verify |
| `CODE_REVIEW` | Security audit: 4 Golden Rules + OWASP mapping + evidence labels |
| `COMPLEX_EXECUTION` | Security hardening: Ponytail YAGNI, scope lock, verification proof |

---

## 13. Gotchas — Security Failure Modes (Consolidated)

### Gotcha 1: Silent Error Swallowing (standards.md §1)
- **Symptom:** `catch {}`, `catch (e) { console.log(e); }`, ignoring failure statuses
- **Remediation:** Structured error handling: typed domain errors, contextual logging, explicit rethrow. **Never swallow.**

### Gotcha 2: Partial Contract Defaults / `?.` Chains (standards.md §Gotcha 3)
- **Symptom:** `user?.profile?.settings?.notifications?.email ?? defaultEmail` masking broken contracts
- **Remediation:** Validate/parse at ingestion boundary (Zod/Pydantic/type guards). Fail fast if required.

### Gotcha 3: Test-Only Seams Leaking (standards.md §Gotcha 4)
- **Symptom:** `public _resetInternalStateForTesting()`, `if (process.env.NODE_ENV === 'test')` in business logic
- **Remediation:** Redesign for testability via clean DI or observable domain events. Test through public interfaces only.

### Gotcha 4: Single-Implementation Factory Bloat (standards.md §Gotcha 1)
- **Symptom:** Over-engineered abstractions for security (e.g., `EncryptionStrategyFactory` for single algorithm)
- **Remediation:** Direct service module. Extract interfaces only when second implementation actively tested.

### Gotcha 5: Virtual DONE Security Claims (execution.md §Gotcha 3)
- **Symptom:** "Security audit complete, all green" without running SAST/DAST/pen-test
- **Remediation:** Run native security tools, cite exit codes and findings. Report `DONE_WITH_CONCERNS` if tools unavailable.

---

## 14. Usage Instructions for AI Review

Khi nạp skill này vào AI Review:

1. **Pre-edit:** Chạy `codegraph_explore` hoặc GitNexus `impact` để trace security boundaries, auth flows, data access paths
2. **Validation check:** Mọi boundary input phải có schema validation (Zod/Pydantic/type guards)
3. **SQL check:** Grep for string interpolation in queries; flag parameterized violations
4. **Secret scan:** Check logs, error responses, client bundles for token/PII leakage
5. **RLS verify:** Confirm RLS policies at DB level cho multi-tenant data
6. **Idempotency verify:** Payments/webhooks/jobs có idempotency keys/natural constraints
7. **Evidence discipline:** Security findings gắn `[measured]`, `[inferred]`, `[guess]`
8. **Completion:** Không claim `DONE` security work without executed verification proof

---

## 15. Changelog

| Version | Date | Changes |
|---|---|---|
| 1.0.0 | 2026-11-13 | Initial creation từ `standards.md` v3.6.0 + `execution.md` v2.3.0 |