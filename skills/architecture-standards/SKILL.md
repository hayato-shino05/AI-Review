---
description: "Architecture standards, testing, concurrency, execution workflows, code review governance from standards.md and execution.md"
priority: high
alwaysApply: true
name: "architecture-standards"
---

# Architecture Standards Skill

**Version:** 1.0.0 | **Source:** `C:\Users\ADMIN\.claude\rules\standards.md` + `C:\Users\ADMIN\.claude\rules\execution.md` | **Updated:** 2026-11-13

## Tổng quan

Skill này đóng gói các tiêu chuẩn kiến trúc, kiểm thử, concurrency, execution workflows, và code review governance từ hai file rules cốt lõi của Claude Code harness cục bộ. Được thiết kế để nạp vào AI Review trên VPS.

---

## 1. Core Contract & Canonical Ownership (standards.md §3)

| Nguyên tắc | Yêu cầu |
|---|---|
| **Single Responsibility** | Mỗi file, module, class, component, function chỉ có một lý do chính để thay đổi |
| **Separation of Concerns** | Presentation, behavior, domain logic, và I/O tách biệt hoàn toàn |
| **Single Source of Truth** | Mỗi khái niệm dùng chung có một định nghĩa chuẩn duy nhất |
| **Reuse Before Reinvention** | Tái sử dụng pattern hiện có trước khi tạo abstraction mới |
| **Consistency** | Tuân thủ pattern dự án đã thiết lập thay vì preference cá nhân |
| **Simplicity** | Ưu tiên KISS, YAGNI, DRY; không future-proof suy đoán |

### Canonical Owners (Bảng quy định chủ sở hữu)

| Concept | Chủ sở hữu chuẩn |
|---|---|
| Design tokens | Theme, resources, CSS variables, design-system config |
| Constants/statuses | Constants module, enum, readonly object |
| Validation | Schema hoặc validator module |
| API contracts | DTOs, response types, serializers, schema definitions |
| Business rules | Domain hoặc service layer |

---

## 2. Layer Boundaries (standards.md §4)

| Layer | Chịu trách nhiệm | KHÔNG được sở hữu |
|---|---|---|
| **Presentation** | UI, layout, styling hooks, bindings, presentation state, event wiring | Core rules, persistence, detailed integration logic |
| **Application** | Use-case orchestration, mapping, transactions, service coordination | Presentation details, mixed persistence/domain decisions |
| **Domain** | Invariants, policies, calculations, decisions, domain validation | UI hoặc avoidable framework glue |
| **Infrastructure** | Database, filesystem, network, queue, cloud SDKs, persistence | Presentation hoặc core business decisions |

**Quy tắc:** Routes/controllers validate boundary input → gọi application services → shape responses. Application services điều phối use cases và transactions; domain modules thực thi rules; infrastructure thực hiện I/O. Không leak ORM objects hoặc internal errors làm public contracts.

---

## 3. Identifier Unity & Naming (standards.md §5.1)

**Một khái niệm domain dùng MỘT tên chuẩn.** Không tạo spelling, synonym, hoặc casing song song tại từng call site.

### Unity Rules

| Rule | Do | Don't |
|---|---|---|
| **Spelling** | `userId` everywhere trong cùng language/style surface | Mix `userId` / `user_id` / `userID` / `idUser` |
| **Synonyms** | Một verb/noun cho một operation: `getUser` **hoặc** `fetchUser` | `getUser` + `fetchUser` + `loadUser` + `retrieveUser` |
| **Booleans** | `is` / `has` / `can` / `should` prefixes nhất quán | `active` vs `isActive` vs `enabled` cho cùng flag |
| **Functions** | Name by outcome/domain action; match verb set module | Vague `handle` / `process` / `do` / `run` |
| **Types/DTOs** | Align stems: `Order`, `orderId`, `getOrder` | `Order` type + `purchase_id` field + `fetchSale()` |
| **Files/exports** | Export names match file/module role | Random renames breaking grep/navigation |

### Khi đổi tên (BẮT BUỘC)
- Chạy GitNexus `impact({target: "symbolName", direction: "upstream"})` hoặc `codegraph_explore` trace tất cả callers trước khi edit
- Rename through all in-repo call sites trong cùng change; không để half-old/half-new
- Không dùng find-and-replace mù không verify call graph

---

## 4. 12 Fowler Code Smells Baseline (standards.md §6.4)

Mọi code review và refactoring pass BẮT BUỘC audit 12 smells:

| Code Smell | What It Is | How to Fix |
|---|---|---|
| **Mysterious Name** | Tên hàm/biến/type/field ambiguous, misleading, cryptic | Rename Variable/Function/Field; align GLOSSARY.md |
| **Duplicated Code** | Cấu trúc code identical/near-identical lặp nhiều nơi | Extract Function, Pull Up Method, consolidate at choke point |
| **Feature Envy** | Method truy cập data/functions của object khác nhiều hơn của mình | Move Function hoặc Extract Function to module owning data |
| **Data Clumps** | Các field/parameter lặp lại chung nhau across scopes | Extract Class, Introduce Parameter Object, typed domain value object |
| **Primitive Obsession** | Dùng primitive types (string, number, raw dict) cho domain concepts | Replace Primitive with Object/Value Object; validated domain wrappers |
| **Repeated Switches** | `switch`/`if-else` identical branching trên cùng type condition | Replace Conditional with Polymorphism, Strategy, map/lookup dispatch |
| **Shotgun Surgery** | Một logic change forces nhiều small modifications rải rác | Move Function/Field to unite responsibilities |
| **Divergent Change** | One class/module bị alter cho nhiều unrelated business reasons | Split Class/Extract Module by distinct actor/reason to change |
| **Speculative Generality** | Unused hooks, abstract hierarchies, generic params cho "just in case" | Collapse Hierarchy, Inline Function/Class; Ponytail YAGNI ladder |
| **Message Chains** | Deep property/method chains coupling to internal topology | Hide Delegate, Extract Function, relocate client logic |
| **Middle Man** | Class/module chỉ delegate majority methods without adding value | Remove Middle Man; allow direct communication |
| **Refused Bequest** | Subclass inherits nhưng không dùng, throw unsupported exceptions | Replace Subclass with Delegate; flatten hierarchy |

---

## 5. Anti-overengineering & Ponytail YAGNI Ladder (standards.md §6.1)

- **Ponytail Ladder:** YAGNI → reuse this repo → stdlib → native platform → already-installed dep → one line → minimum working code. **Shortest working diff wins.**
- **No unrequested abstractions:** Cấm single-implementation interfaces, single-product factories, unused config options.
- **Root-Cause Choke Point Fix:** Luôn grep all callers trước khi edit. Fix shared choke point **một lần** nơi tất cả callers route through; không vá symptom tại caller sites.
- **Native Strict Mode Over Watchdogs:** Khi runtime/framework/OS cung cấp fail-fast flag (port in use, lock held, config invalid), enable flag thay vì viết external guard detect symptom sau. Native check ít lines hơn, zero polling, report real error at source.

---

## 6. 5-Question Test Quality Gate & Test Minimalism (standards.md §6.2)

Trước khi add/keep/approve bất kỳ test nào, verify:

1. **Pins behavior changed?** Test pin actual behavior/invariant change quan trọng đến user/contract?
2. **Fails if behavior broke?** Test sẽ fail reliably nếu domain/contract logic broken?
3. **Duplicates existing test?** Test duplicate coverage existing without bảo vệ distinct edge/failure mode?
4. **Snapshot / private call-shape?** Fragile snapshot hoặc test private helpers/call-shape thay vì public behavior?
5. **Mock-only tautology?** Test chỉ verify mock A called by mock B with mock data?

---

## 7. Red-Green Bug Fix Discipline & Junk Test Bans (standards.md §6.3)

### Red-Green Bug Fix Discipline
- Mọi bug fix **BẮT BUỘC** viết minimal reproduction test trước
- Reproduction test **PHẢI FAIL** trước fix (Red) và **PASS** sau fix (Green)

### Junk Test Pattern Bans (CẤM)
- **Mock mirrors:** Tests asserting chỉ mock methods called in order with mock arguments
- **Assert-true tautologies:** Assertions không thể fail hoặc test trivial language/mock constructs
- **Test-only production seams:** Add public methods, flags, complexity vào production code chỉ để facilitate testing
- **Coverage-only bloat:** Tests authored purely inflate line coverage % without bảo vệ real domain invariants

---

## 8. Security, API, Reliability (standards.md §7)

### 7.1 Error Contract & Logging
| Rule | Requirement |
|---|---|
| Typed/domain errors | Prefer domain/application error types/codes over raw strings/exceptions leaking across layers |
| No swallow | Không bao giờ empty `catch` / bare ignore. Catch chỉ để recover, translate, hoặc rethrow with context |
| User vs internal | Client/user message safe và actionable; stack, internals, secrets chỉ trong logs |
| Shape | Same API/service family dùng một error envelope (code, message, details) — không invent new shape per handler |
| Levels | `error` = failed op cần attention; `warn` = degraded/recoverable anomaly; `info`/`debug` = normal flow |
| Correlation | Include request/job/correlation id; keep fields structured và PII-free |

### 7.2 Timeouts, Retries, Idempotency
- **Timeouts** trên external I/O at infrastructure boundaries; không hang unbounded
- **Retry** chỉ safe/transient failures (timeout, 429/503, connection reset). Không blind-retry non-idempotent writes
- **Idempotency:** payments, webhooks, job consumers, client-retried writes cần idempotency key, natural unique constraint, hoặc explicit at-least-once handler không double-charge/double-create
- Backoff with jitter khi retry; cap attempts; surface final failure clearly

### 7.3 API Versioning & Breaking Changes
- Version public APIs deliberately (URL, header, package major — follow project convention)
- **Breaking** = remove/rename field, change type/meaning, tighter validation, auth change rejecting prior clients. Prefer additive changes
- Breaking change requires: version bump hoặc coordinated migration path, update consumers you own, note in changelog/release notes
- Không silently change field names/semantics trên existing version

### 7.4 Time, Money, Locale
- Store/compute time in **UTC** (hoặc explicit project standard); convert to local chỉ tại display/boundary. Không mix naive local và UTC without labeling
- **Money:** integer minor units hoặc decimal/money type — **KHÔNG BAO GIỜ** binary float cho currency math/storage
- Locale/currency/timezone là explicit inputs hoặc config, không implicit machine locale

### 7.5 Dependencies, Concurrency, Data Changes
| Area | Rule |
|---|---|
| Dependencies | Prefer stdlib/existing project libs trước khi add package. Pin/lock versions. Không add second utility lib cho cùng job |
| Concurrency | Treat shared mutable state as unsafe by default. Check-then-act on shared data cần lock, transaction, atomic compare — không assume single-threaded safety across await/threads |
| Migrations | Prefer backward-compatible, expandable migrations (add → backfill → switch → drop). No silent destructive migrate in production. Expand/contract khi zero-downtime matters |
| Feature dual-paths | Temporary flags/dual code cần owner và removal plan; không leave permanent parallel implementations |

---

## 9. Execution Workflow & Methodology Routing (execution.md §1.1)

| Need | Route |
|---|---|
| Product brief, PRD, architecture, sprint, stories | **BMAD** |
| Implementation, refactor, TDD, verification, branch finish | **Superpowers** |
| Bug/regression | reproduce → isolate root cause → minimal fix → verify |
| Current external-library behavior | Context7 hoặc official docs |
| Harness/runtime/workflow change | Harness engineering lane |
| UI | UI skill when useful + `ui-ux.md` |
| Code map/trace/impact | Tri-Step Pipeline: CodeGraph → GitNexus → Serena → local search fallback |

**Default:** BMAD plans; Superpowers executes and verifies.

---

## 10. Mandatory Tri-Step Code Intelligence Pipeline (execution.md §1.1.1)

### Step 1 — Explore-First (`codegraph_explore`)
- Query bằng **Symbol Bag Heuristic**: space-separated symbol names (`AuthService login verifyToken`, `Router resolveController`)
- Verbatim Code Reading: line-numbered source, AST caller/callee relations, dynamic-dispatch hops

### Step 2 — Scoped Execution (Ponytail YAGNI & Scope Lock)
- Ponytail YAGNI ladder: shortest working diff wins; ban speculative abstractions
- Enforce `<scope_lock>`: confine modifications to declared target files + companion test files
- Root-Cause Choke Point: fix once at shared path

### Step 3 — Verification & Impact (`gitnexus impact` & `detect_changes`)
- **Upstream Blast Radius:** `impact({target: "symbolName", direction: "upstream"})` trước khi edit shared symbols; inspect d=1 (WILL BREAK), d=2 (LIKELY AFFECTED), d=3 (MAY NEED TESTING)
- **Pre-commit Diff Audit:** `detect_changes({scope: "all"})` trước commit
- **Risk Warning:** Halt khi risk HIGH/CRITICAL; không bao giờ treat `risk: UNKNOWN` as all-clear

---

## 11. Prepare Gate (Pre-Flight Readiness Protocol) (execution.md §1.1.2)

**MANDATORY** — Trước khi Enter Execute phase (bất kỳ code modification), agent PHẢI satisfy 4 pre-conditions:

1. **Scope Lock Confirmed:** Target scope (`<scope_lock>`) và companion test file (`Companion Test Guard`) explicitly identified và locked
2. **Environment Ready:** All credentials, env vars, dependent tools, access permissions verified available
3. **Reproduction Proof (Red-Green TDD):** Minimal reproduction test MUST written và confirmed FAILING (Red) trước fix; fix MUST make PASS (Green)
4. **Evidence Labels Assigned:** Every technical assumption/hypothesis/inference MUST carry explicit label: `[measured]` (empirical), `[inferred]` (code-graph deduction), hoặc `[guess]` (unverified — state assumptions, risks, verification path)

---

## 12. Request Classes & Execution Contracts (execution.md §1.2)

| Request Class | Trigger Intent | Execution Contract Invariant |
|---|---|---|
| `QUESTION` | Informational inquiries, concept lookups | Concise response: max 3 sentences OR 3 bullets; zero filler, no unsolicited code blocks/tables |
| `DEBUG` | Bug fixing, runtime errors, crashes | Strict Red-Green TDD; Root-Cause Choke Point; ban caller-site symptom patching |
| `CODE_REVIEW` | Code review, PR inspection, diff audits | 4 Golden Rules: Max 3 rounds hard stop, Scoped review from round 2, Pattern Grouping, No Re-flagging |
| `DESIGN_UI` | UI, components, CSS, layout, accessibility | Anti-AI-Slop gate (§2.1 `ui-ux.md`); Touch targets >= 44x44px; text contrast >= 4.5:1 |
| `COMPLEX_EXECUTION` / `SIMPLE_EXECUTION` | New features, refactoring, multi-file tasks | Ponytail YAGNI ladder; confine edits to target scope; ban junk comments; explicit completion status |

---

## 13. Code Review Loop Governance — 4 Golden Rules (execution.md §8)

1. **3-Round Limit (Max 3 Rounds Hard Stop)**
   - Max 3 exchange cycles Coder ↔ Reviewer
   - After round 3 unresolved → halt auto-patching, transition to Approach Review / Architectural Redirection

2. **Scoped Review**
   - Round 1: Review entire diff
   - Round 2+: Review ONLY diff of fix just applied (commit hash/uncommitted changes). **Không re-scan whole PR/workspace**

3. **Pattern Grouping**
   - Group defects by specific category/pattern
   - Every bug report MUST specify `file_path:line_number`
   - Fix at Root-cause choke point: resolve thoroughly at shared choke point, sweep all locations sharing pattern

4. **No Re-flagging / Frozen Contract**
   - Issues reported in previous round KHÔNG được re-raise; preserve agreed scope contract (Frozen Contract)

---

## 14. Completion & Scope (execution.md §6)

**Statuses:** `DONE` (verified), `DONE_WITH_CONCERNS` (residual risk/partial proof), `BLOCKED` (external unblock needed), `NEEDS_CONTEXT` (exact evidence missing)

**Default format:** `STATUS | REASON | ATTEMPTED | RECOMMENDATION`

**Before ship/review:**
1. Recover stated intent from request/spec/PR/commits
2. Compare changed files/behavior with intent
3. Flag unrelated work as `SCOPE CREEP`
4. Flag missing acceptance/tests/docs as `REQUIREMENTS MISSING`
5. Report `Scope Check: CLEAN`, `DRIFT DETECTED`, hoặc `REQUIREMENTS MISSING`

---

## 15. Evidence-Labeling Mandate (CLAUDE.md + execution.md)

**ALL technical claims, verification results, bug triage, performance metrics, architectural statements MUST carry explicit evidence labels:**
- `[measured]`: empirical numbers từ terminal runs, test suites, benchmarks, eval runners, telemetry (cite exact command, output, metric)
- `[inferred]`: grounded deductions từ CodeGraph AST, GitNexus blast radius/call graphs, concrete code analysis
- `[guess]`: unverified hypotheses (MUST state assumptions, risks, empirical verification path)

**Strictly ban unsubstantiated claims and Virtual DONE without `[measured]` proof.**

---

## 16. Gotchas — Real-World Failure Modes (Consolidated)

### Gotcha 1: Single-Implementation Factory Bloat (standards.md)
- **Symptom:** Interface + Factory + Impl + Strategy cho sole provider
- **Remediation:** Write direct service module/class. Không extract interfaces/factories cho đến khi second implementation actively implemented + tested.

### Gotcha 2: Mock-Mirror Tautology (standards.md)
- **Symptom:** Unit test mocks all deps, chỉ assert mock call counts
- **Remediation:** Enforce 5-Question Test Gate. Test observable domain outcomes. Use real parsers/schemas/in-memory fakes; mock chỉ at true external I/O boundaries.

### Gotcha 3: Partial Contract Defaults / `?.` Chains (standards.md)
- **Symptom:** Proliferating `user?.profile?.settings?.notifications?.email ?? defaultEmail`
- **Remediation:** Validate/parse external payloads into strictly typed models at boundaries (Zod/Pydantic/type guards). Fail fast at ingestion nếu required.

### Gotcha 4: Test-Only Seams Leaking to Production (standards.md)
- **Symptom:** `public _resetInternalStateForTesting()`, `if (process.env.NODE_ENV === 'test')` trong business logic
- **Remediation:** Redesign for testability via clean DI or observable domain events. Test strictly through public interfaces.

### Gotcha 5: Phantom Agent `Execute` Hallucination (execution.md)
- **Symptom:** Spawn `subagent_type: "Execute"` hoặc plans wait for "Execute" agent
- **Remediation:** CLI chỉ có `Explore`, `Plan` agents. Execute phase delegate to domain-specialist subagents hoặc direct tool use.

### Gotcha 6: Scope Creep & Opportunistic Modification Drift (execution.md)
- **Symptom:** Fix one function → opportunistically refactor neighboring modules, reformat entire file
- **Remediation:** Comply strictly `<scope_lock>`. Edit chỉ target file + test file under Companion Test Guard.

### Gotcha 7: Virtual `DONE` Claim / No-Run Illusion (execution.md)
- **Symptom:** Report `STATUS: DONE` without running test/build/lint/typecheck
- **Remediation:** Virtual `DONE` strictly forbidden. Run native test command, cite exit codes with actual output.

### Gotcha 8: Coder-Reviewer Endless Ping-Pong (execution.md)
- **Symptom:** >3 rounds critique, repeating same issues, arguing code style
- **Remediation:** Lock Max 3 Rounds Hard Stop. Round 2+ review only scoped diff of fix commit. Beyond round 3 → Architectural Redirection.

### Gotcha 9: Unsubstantiated Technical Claims (execution.md)
- **Symptom:** Vague adjectives ("slower", "broken", "better"), claim DONE without evidence labels
- **Remediation:** Enforce Evidence-Labeling Mandate. Require `[guess]` declare assumptions/verification paths. Permit `DONE` only with `[measured]` proof.

---

## 17. Tiered Model Delegation Strategy (Prompt Leverage) (execution.md §1.4)

| Tier | Model | Use For |
|---|---|---|
| **Haiku** (Economy/Fast) | Mandatory for: auxiliary workflows, codebase surveys, regex scans, unit/smoke tests, cache sync (`sync-skills.js`), linting, benchmarks, syntax verification, junior PR reviews |
| **Sonnet** (Mid/Workhorse) | Scoped feature implementations, bug fixing at shared choke points, routine TDD cycles, standard multi-axis code reviews |
| **Opus** (Top/Strategic) | **STRICTLY RESERVED** for: deep architectural design (BMAD workflows), strategic multi-domain trade-offs, complex refactoring roadmaps, high-blast-radius decision audits. **Never burn Opus on routine file edits/test executions.** |

---

## 18. Usage Instructions for AI Review

Khi nạp skill này vào AI Review, các quy tắc sau áp dụng:

1. **Pre-edit verification:** Luôn chạy `codegraph_explore` hoặc GitNexus `impact` trước khi modify architecture, introduce shared symbols, hoặc refactor modules
2. **Test discipline:** Mọi bug fix yêu cầu minimal reproduction test FAIL trước → PASS sau (Red-Green)
3. **Scope discipline:** Bám sát `<scope_lock>`; chỉ edit companion test file cho Red-Green TDD
4. **Evidence discipline:** Mọi technical conclusion phải gắn `[measured]`, `[inferred]`, hoặc `[guess]`
5. **Review discipline:** Max 3 rounds; Round 2+ scoped to fix diff only; Pattern grouping with `file_path:line_number`; No re-flagging
6. **Completion discipline:** Không claim `DONE` without fresh executed verification proof (exit codes, test outputs)

---

## 19. Changelog

| Version | Date | Changes |
|---|---|---|
| 1.0.0 | 2026-11-13 | Initial creation từ `standards.md` v3.6.0 + `execution.md` v2.3.0 |