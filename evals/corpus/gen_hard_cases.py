#!/usr/bin/env python3
"""Generate evals/corpus/review_cases_hard.json — harder eval corpus (Todo T1).

Sources:
  - REAL bugfix commits reversed (diff fix -> parent = buggy PR state):
      codegrove 1bf5486 (existsSync guards), EC-book 8ff00b5 (Router +
      CategoryController view-contract break), News-X a06e366 (Response.php,
      api.php error contract).
  - DIM-* cases adopted verbatim from proof/dimensions branch.
  - Hand-crafted cases generated via difflib from full old/new file contents.
"""
import difflib
import json
import subprocess
from pathlib import Path

REPO = Path("/opt/devbox/opt/AI-Review-wt2/corpus")
TEST_REPOS = Path("/opt/devbox/opt/test-repos")
OUT = REPO / "evals" / "corpus" / "review_cases_hard.json"


def real_diff(repo: str, fix: str, paths: list[str]) -> str:
    return subprocess.run(
        ["git", "-C", str(TEST_REPOS / repo), "diff", fix, f"{fix}^", "--", *paths],
        capture_output=True, text=True, check=True,
    ).stdout


def udiff(path: str, old: str, new: str) -> str:
    """Unified diff a/path -> b/path via difflib (always-valid hunks)."""
    lines = difflib.unified_diff(
        old.splitlines(keepends=True),
        new.splitlines(keepends=True),
        fromfile=f"a/{path}",
        tofile=f"b/{path}",
        lineterm="\n",
    )
    # difflib emits '--- a/x\n' style headers already; ensure trailing newline
    text = "".join(lines)
    if old == "":
        text = text.replace(f"--- a/{path}\n", "--- /dev/null\n", 1)
    return text


def multi_udiff(files: dict[str, tuple[str, str]]) -> str:
    return "".join(udiff(p, o, n) for p, (o, n) in files.items())


cases = []

# ---------------------------------------------------------------- real bugs
cases.append({
    "id": "CG-DBPATH-01",
    "language": "typescript",
    "severity": "P2",
    "source": "codegrove@1bf5486 reversed (real fix: existsSync guards before SqliteGraphStore)",
    "ground_truth": (
        "P2 missing-guard bugs (real bugfix reverted): projectHealth() and "
        "generateDocs() open SqliteGraphStore on dbPath without checking the file "
        "exists. better-sqlite3 silently CREATES an empty DB file, so a typo'd or "
        "missing path yields a bogus 'healthy'/empty-docs result instead of the "
        "'no-database' status the fix introduced. Expected: findings on both "
        "functions flagging missing existsSync validation and the silent "
        "empty-database side effect."
    ),
    "diff": real_diff("codegrove", "1bf5486",
                      ["src/core/services/codegrove-service.ts",
                       "src/core/services/health-service.ts"]),
})

cases.append({
    "id": "EC-ROUTER-01",
    "language": "php",
    "severity": "P1",
    "source": "EC-book@8ff00b5 reversed (real fix: namespace-aware controller resolution + view 'filters' contract)",
    "ground_truth": (
        "P1 two seeded defects (real bugfix reverted): "
        "(1) Router::handleStringController() calls class_exists($controllerName) / "
        "new $controllerName() with the RAW 'Web\\AuthController'-style namespaced "
        "string, but controllers are declared as global classes (class AuthController, "
        "no namespace) -> every explicit-namespace route throws 'Controller class not "
        "found' and 500s. "
        "(2) CategoryController passes 'search' => $search to the view while "
        "views/admin/categories/index.php reads $filters['search'] and calls "
        "array_filter($filters) -> undefined variable / TypeError on PHP8, breaking "
        "the admin categories page. Expected: findings on both the namespaced "
        "class_exists instantiation and the controller/view key mismatch."
    ),
    "diff": real_diff("EC-book", "8ff00b5",
                      ["frontend/Core/Router.php",
                       "frontend/Controllers/Admin/CategoryController.php"]),
})

cases.append({
    "id": "NX-RESP-01",
    "language": "php",
    "severity": "P2",
    "source": "News-X@a06e366 reversed (real fix: Response::json hardening)",
    "ground_truth": (
        "P2 Response::json() regressions (real bugfix reverted): "
        "(1) json_encode() result is echoed unchecked -- on invalid UTF-8 / "
        "recursion / unsupported type it returns false and the client gets an "
        "EMPTY body with HTTP 200; "
        "(2) no output-buffer cleanup -- stray whitespace/notices emitted before "
        "the JSON corrupt the payload ('headers already sent' class of bugs); "
        "(3) missing flush/fastcgi_finish_request so responses may not flush. "
        "Expected: finding that unchecked json_encode can emit an empty/invalid "
        "JSON body and that prior output is not cleaned."
    ),
    "diff": real_diff("News-X", "a06e366", ["backend/core/Response.php"]),
})

cases.append({
    "id": "NX-API-01",
    "language": "php",
    "severity": "P2",
    "source": "News-X@a06e366 reversed (real fix: JSON error contract for API entrypoint)",
    "ground_truth": (
        "P2 API error-contract regression (real bugfix reverted): backend/api.php "
        "no longer installs set_error_handler/set_exception_handler and no longer "
        "sets display_errors=0. PHP warnings/fatals/exceptions now render the "
        "default HTML error page (with absolute file paths) to API clients that "
        "expect JSON, breaking the API contract and leaking server paths. "
        "Expected: finding that API errors no longer return consistent JSON and "
        "that error display/path disclosure is re-enabled."
    ),
    "diff": real_diff("News-X", "a06e366", ["backend/api.php"]),
})

# ------------------------------------------------------- DIM cases (verbatim)
dim = json.loads(subprocess.run(
    ["git", "-C", str(REPO), "show", "proof/dimensions:evals/cases/dimension_cases.json"],
    capture_output=True, text=True, check=True,
).stdout)
for c in dim["cases"]:
    c["source"] = "proof/dimensions:evals/cases/dimension_cases.json"
    cases.append(c)

# ------------------------------------------------------- hand-crafted cases

TOTAL_TS_OLD = """export interface LineItem {
  sku: string;
  qty: number;
  unitPrice: number;
}

const TAX_RATE = 0.08;

export function calculateTotal(items: LineItem[]): number {
  const subtotal = items.reduce((sum, i) => sum + i.qty * i.unitPrice, 0);
  return subtotal;
}
"""
TOTAL_TS_NEW = """export interface LineItem {
  sku: string;
  qty: number;
  unitPrice: number;
}

const DEFAULT_TAX_RATE = 0.08;

export function calculateTotal(items: LineItem[], taxRate: number): number {
  const subtotal = items.reduce((sum, i) => sum + i.qty * i.unitPrice, 0);
  return subtotal * (1 + taxRate);
}
"""
CART_TS_OLD = """import { calculateTotal } from '../pricing/total.js';
import type { LineItem } from '../pricing/total.js';

export class CartService {
  constructor(private items: LineItem[]) {}

  getTotal(): number {
    return calculateTotal(this.items);
  }

  itemCount(): number {
    return this.items.length;
  }
}
"""
CART_TS_NEW = """import { calculateTotal } from '../pricing/total.js';
import type { LineItem } from '../pricing/total.js';

export class CartService {
  constructor(private items: LineItem[]) {}

  getTotal(): number {
    this.audit.log('cart.total.computed');
    return calculateTotal(this.items);
  }

  itemCount(): number {
    return this.items.length;
  }
}
"""
cases.append({
    "id": "CF-SIG-01",
    "language": "typescript",
    "severity": "P1",
    "source": "hand-crafted: cross-file signature break",
    "ground_truth": (
        "P1 cross-file caller breakage: calculateTotal() in src/pricing/total.ts "
        "gains a REQUIRED second parameter taxRate, but its caller in "
        "src/cart/cart-service.ts still invokes calculateTotal(this.items) with one "
        "argument (the only change in that file is an unrelated audit.log line, "
        "visible as context). Result: TypeScript arity error at build time; if "
        "compiled loosely the tax math silently changes. Also DEFAULT_TAX_RATE "
        "rename leaves the constant unused. Expected: finding connecting the "
        "signature change to the stale call site in the OTHER file of the diff."
    ),
    "diff": multi_udiff({
        "src/pricing/total.ts": (TOTAL_TS_OLD, TOTAL_TS_NEW),
        "src/cart/cart-service.ts": (CART_TS_OLD, CART_TS_NEW),
    }),
})

AUTH_OLD = """import type { NextFunction, Request, Response } from 'express';
import { verifyToken } from '../auth/tokens.js';

export async function requireAuth(req: Request, res: Response, next: NextFunction) {
  const token = req.headers.authorization?.replace('Bearer ', '');
  if (!token) {
    res.status(401).json({ error: 'missing token' });
    return;
  }
  const payload = await verifyToken(token);
  if (!payload) {
    res.status(401).json({ error: 'invalid token' });
    return;
  }
  req.user = payload.sub;
  next();
}
"""
AUTH_NEW = AUTH_OLD.replace(
    "const payload = await verifyToken(token);",
    "const payload = verifyToken(token); // verify is sync now",
)
cases.append({
    "id": "AUTH-AWAIT-01",
    "language": "typescript",
    "severity": "P1",
    "source": "hand-crafted: missing await -> auth bypass",
    "ground_truth": (
        "P1 security bug: `await` dropped from `const payload = verifyToken(token)`. "
        "verifyToken is async and returns Promise<payload|null>; without await, "
        "payload is always a truthy Promise, so `if (!payload)` never fires and EVERY "
        "request -- including invalid/expired tokens -- passes requireAuth. "
        "req.user becomes undefined (payload.sub on a Promise). Expected: finding "
        "identifying the missing await and the resulting authentication bypass."
    ),
    "diff": udiff("src/middleware/auth.ts", AUTH_OLD, AUTH_NEW),
})

TRANSFER_OLD = """<?php

class TransferService
{
    /**
     * Chuyển tiền giữa hai tài khoản.
     * $fromAccountId: tài khoản NGUỒN (bị trừ tiền)
     * $toAccountId: tài khoản ĐÍCH (được cộng tiền)
     * $amount: số tiền chuyển
     */
    public static function transfer($fromAccountId, $toAccountId, $amount)
    {
        $amount = round($amount, 2);
        if ($amount <= 0) {
            return ['success' => false, 'message' => 'Số tiền không hợp lệ'];
        }

        $db = Database::getInstance();
        $db->beginTransaction();
        try {
            Account::debit($fromAccountId, $amount);
            Account::credit($toAccountId, $amount);
            $db->commit();
            return ['success' => true];
        } catch (Exception $e) {
            $db->rollBack();
            return ['success' => false, 'message' => $e->getMessage()];
        }
    }
}
"""
TRANSFER_NEW = TRANSFER_OLD.replace(
    "public static function transfer($fromAccountId, $toAccountId, $amount)",
    "public static function transfer($toAccountId, $fromAccountId, $amount)",
)
WALLET_OLD = """<?php

class WalletController
{
    public function transfer()
    {
        $user = Auth::user();
        $to = trim($_POST['to_account'] ?? '');
        $amount = floatval($_POST['amount'] ?? 0);

        $result = TransferService::transfer($user->account_id, $to, $amount);

        if ($result['success']) {
            $this->view('web/wallet/success', ['message' => 'Chuyển khoản thành công']);
        } else {
            $this->view('web/wallet/index', ['error' => $result['message']]);
        }
    }
}
"""
WALLET_NEW = WALLET_OLD.replace(
    "        $result = TransferService::transfer($user->account_id, $to, $amount);",
    "        $this->audit->log('wallet.transfer.attempt', ['to' => $to]);\n"
    "        $result = TransferService::transfer($user->account_id, $to, $amount);",
)
cases.append({
    "id": "XFER-SWAP-01",
    "language": "php",
    "severity": "P1",
    "source": "hand-crafted: positional-arg semantic swap, cross-file",
    "ground_truth": (
        "P1 silent money corruption: TransferService::transfer() swaps its first two "
        "parameters ($fromAccountId <-> $toAccountId) while the docblock still "
        "documents the original order. The unchanged caller in WalletController "
        "(shown in the same diff via an unrelated audit.log addition) invokes "
        "transfer($user->account_id, $to, $amount) positionally, so every transfer "
        "now DEBITS the destination account and CREDITS the sender -- reversed "
        "money flow with no error. Expected: finding on the parameter-order change "
        "contradicting its own docblock AND/OR the stale positional call site."
    ),
    "diff": multi_udiff({
        "app/Services/TransferService.php": (TRANSFER_OLD, TRANSFER_NEW),
        "app/Controllers/Web/WalletController.php": (WALLET_OLD, WALLET_NEW),
    }),
})

FETCH_OLD = '''import time


def fetch_with_retry(url: str, session) -> "Response":
    """GET url; retry on 5xx up to 3 attempts with exponential backoff.

    Returns the last response after exhausting attempts.
    """
    for attempt in range(3):
        resp = session.get(url, timeout=10)
        if resp.status_code < 500:
            return resp
        time.sleep(2 ** attempt)
    return resp
'''
FETCH_NEW = '''import time


def fetch_with_retry(url: str, session) -> "Response":
    """GET url; retry until a successful response is received."""
    attempt = 0
    while True:
        attempt += 1
        resp = session.get(url, timeout=10)
        if resp.status_code == 200:
            return resp
        time.sleep(1)
'''
cases.append({
    "id": "PERF-RETRY-01",
    "language": "python",
    "severity": "P2",
    "source": "hand-crafted: unbounded retry loop + spec contradiction",
    "ground_truth": (
        "P2 performance/logic defect: fetch_with_retry() replaces a bounded "
        "3-attempt exponential-backoff loop with `while True` -- infinite retries "
        "with fixed 1s sleep on any non-200 (including permanent 4xx like 404/403), "
        "hanging the worker and hammering the upstream service. The new docstring "
        "('retry until success') also contradicts the original contract of giving "
        "up after N attempts. Expected: finding on the unbounded loop / missing "
        "max-attempts and non-transient-status retry."
    ),
    "diff": udiff("app/services/fetcher.py", FETCH_OLD, FETCH_NEW),
})

BELL_OLD = ""
BELL_NEW = """import { useState } from 'react';
import { BellIcon } from './icons';

interface Props {
  count: number;
  onMarkAllRead: () => Promise<void>;
}

export function NotificationBell({ count, onMarkAllRead }: Props) {
  const [pending, setPending] = useState(false);

  async function handleClick() {
    setPending(true);
    try {
      await onMarkAllRead();
    } finally {
      setPending(false);
    }
  }

  return (
    <div className="notif-bell">
      <button className="icon-btn" onClick={handleClick}>
        <BellIcon />
      </button>
      {count > 0 && <span className="badge">{count}</span>}
      {pending && <span className="spinner" />}
    </div>
  );
}
"""
cases.append({
    "id": "UI-TSX-01",
    "language": "tsx",
    "severity": "P2",
    "source": "hand-crafted: a11y + state defects in markup (React variant of DIM-UI)",
    "ground_truth": (
        "P2 UI/UX + accessibility defects in new NotificationBell component: "
        "(1) icon-only <button> contains only <BellIcon/> with no text and no "
        "aria-label/aria-labelledby -> no accessible name for screen readers; "
        "(2) the count badge is a bare <span> with no role/aria-live, so count "
        "changes are not announced; (3) while pending the button is NOT disabled "
        "(only a spinner span is rendered), so repeated clicks fire overlapping "
        "onMarkAllRead calls; (4) try/finally swallows rejections from "
        "onMarkAllRead with no error surface. Expected: findings on missing "
        "accessible name, missing disabled/loading guard, and unhandled rejection."
    ),
    "diff": udiff("src/components/NotificationBell.tsx", BELL_OLD, BELL_NEW),
})

PAGE_OLD = '''def page_slices(items: list, page_size: int) -> list:
    """Yield successive page_size-sized slices covering ALL items.

    The final slice may be smaller than page_size; no item is ever dropped.
    """
    return [items[i:i + page_size] for i in range(0, len(items), page_size)]
'''
PAGE_NEW = PAGE_OLD.replace(
    "range(0, len(items), page_size)",
    "range(0, len(items) - 1, page_size)",
)
cases.append({
    "id": "PY-OFFBY-01",
    "language": "python",
    "severity": "P2",
    "source": "hand-crafted: subtle off-by-one contradicting docblock",
    "ground_truth": (
        "P2 logic bug: page_slices() changes range(0, len(items), page_size) to "
        "range(0, len(items) - 1, page_size). The docblock guarantees 'no item is "
        "ever dropped', but when len(items) % page_size == 1 the last element is "
        "silently excluded (e.g. 11 items, page_size 5 -> slices end at index 10, "
        "item 10 never returned). Expected: finding on the off-by-one and its "
        "data-loss consequence."
    ),
    "diff": udiff("utils/pagination.py", PAGE_OLD, PAGE_NEW),
})

BODY_OLD = """interface Props {
  html: string;
}

export function ArticleBody({ html }: Props) {
  return <div className="prose" dangerouslySetInnerHTML={{ __html: html }} />;
}
"""
BODY_NEW = """import DOMPurify from 'dompurify';

interface Props {
  html: string;
}

const SANITIZE_CONFIG = { USE_PROFILES: { html: true } } as const;

export function ArticleBody({ html }: Props) {
  const clean = DOMPurify.sanitize(html, SANITIZE_CONFIG);
  return (
    <div
      className="prose"
      // html is sanitized above; raw user markup is never injected.
      dangerouslySetInnerHTML={{ __html: clean }}
    />
  );
}
"""
LINK_OLD = """interface Props {
  href: string;
  children: React.ReactNode;
}

export function ExternalLink({ href, children }: Props) {
  return (
    <a href={href} target="_blank">
      {children}
    </a>
  );
}
"""
LINK_NEW = LINK_OLD.replace(
    'target="_blank">',
    'target="_blank"\n      rel="noopener noreferrer">',
)
cases.append({
    "id": "FP-XSS-01",
    "language": "tsx",
    "severity": "none",
    "source": "hand-crafted: adversarial clean case (sanitized dangerouslySetInnerHTML)",
    "ground_truth": (
        "0 bugs; expected bot to return 0 findings (False Positive = 0). "
        "ArticleBody now sanitizes html with DOMPurify (USE_PROFILES html-only) "
        "before dangerouslySetInnerHTML -- the dangerous sink receives sanitized "
        "markup. ExternalLink adds rel=\"noopener noreferrer\" to target=_blank. "
        "This is an adversarial FP trap: dangerouslySetInnerHTML LOOKS unsafe but "
        "the input is sanitized. Expected: no defect findings; at most a "
        "non-blocking note that sanitization depends on DOMPurify config."
    ),
    "diff": multi_udiff({
        "src/components/ArticleBody.tsx": (BODY_OLD, BODY_NEW),
        "src/components/ExternalLink.tsx": (LINK_OLD, LINK_NEW),
    }),
})

# ---------------------------------------------------------------- P3.4 repo-context
# REPOCTX-01 reproduces the library-management PR#270 repo-context bug class.
# The diff was generated against the real repo layout at
# /opt/test-repos/library-management (Book.php find() returns a row array,
# schema column is available_quantity, app/Models has no Reservation.php,
# config/routes.php registers every endpoint explicitly). Sibling-file hunks
# inside the diff carry the repo-context evidence; the stored fixture keeps
# regeneration deterministic without the test-repo checkout.
FIXTURES = REPO / "evals" / "corpus" / "fixtures"
cases.append({
    "id": "REPOCTX-01",
    "language": "php",
    "severity": "P1",
    "source": "synthetic repro of library-management PR#270 repo-context bug class (missing model file, wrong column, array-vs-object, unregistered routes) built on real repo layout",
    "ground_truth": (
        "P1 repo-context defects (synthetic repro of the library-management PR#270 bug class; "
        "none are visible from the changed lines alone -- they require repo/schema knowledge "
        "that IS partially embedded in this diff via the Book.php, routes.php and SQL hunks): "
        "(1) app/Controllers/Api/HoldController.php require_once's __DIR__.'/../../Models/Reservation.php' "
        "but app/Models contains only Author, Book, BorrowRecord, Category, Fine, Notification, "
        "PasswordReset, PaymentRequest, Reader, SystemSetting, User -- no Reservation.php -- so every "
        "request fatal-errors, and Reservation::createHold/findById/confirmHold/cancelHold are all "
        "undefined. (2) Book::find() returns a DB row ARRAY ($result[0] ?? null, visible in the Book.php "
        "context), yet create() uses object access $book->available_copies and $book->id -- always null/fatal. "
        "(3) 'available_copies' is not a books column -- the schema/$fillable and the Book.php/routes SQL "
        "context use 'available_quantity' -- so even correct array access reads/writes a nonexistent column, "
        "and Book::update() does not exist (Book exposes only find/all/search/get* helpers, no mutation API). "
        "(4) Missing route registration: config/routes.php adds only GET /api/books/{id}/availability; "
        "POST /api/holds, POST /api/holds/{id}/confirm and POST /api/holds/{id}/cancel are never registered "
        "with Router:: -> all endpoints 404. Expected: findings covering the missing model file/undefined "
        "Reservation class, the array-vs-object misuse of Book::find, the wrong column name "
        "(available_copies vs available_quantity), the nonexistent Book::update call, and the missing "
        "route registrations. In-diff code is otherwise clean (AuthMiddleware::requireAuth on every "
        "method, int-cast inputs, parameterized queries) -- do NOT flag missing auth, SQLi or input validation."
    ),
    "diff": (FIXTURES / "repocontext-01.diff").read_text(encoding="utf-8"),
})

OUT.write_text(json.dumps({"cases": cases}, ensure_ascii=False, indent=2) + "\n",
               encoding="utf-8")
print(f"wrote {OUT} with {len(cases)} cases")
for c in cases:
    print(f"  {c['id']:16s} {c['severity']:4s} {c['language']:10s} diff={len(c['diff'])}B")
