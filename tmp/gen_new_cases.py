#!/usr/bin/env python3
"""One-off: append 7 new hard cases to evals/corpus/review_cases_hard.json
and backfill `bug_class` on all cases. Diffs built via difflib so hunks
are always valid unified diffs."""
import difflib
import json
from pathlib import Path

CORPUS = Path("/opt/AI-Review/evals/corpus/review_cases_hard.json")


def udiff(path: str, old: str, new: str) -> str:
    lines = difflib.unified_diff(
        old.splitlines(keepends=True),
        new.splitlines(keepends=True),
        fromfile=f"a/{path}",
        tofile=f"b/{path}",
        lineterm="\n",
    )
    text = "".join(lines)
    if old == "":
        text = text.replace(f"--- a/{path}\n", "--- /dev/null\n", 1)
    return text


# ---------------------------------------------------------------- new cases

ORDER_OLD = """package shop;

public class OrderService {
    private static final int MAX_ORDER_CENTS = 10_000_000; // $100k cap

    /**
     * Compute the order total in cents.
     * quantity and unitPriceCents arrive already validated > 0 by the caller.
     */
    public int totalCents(int quantity, int unitPriceCents) {
        return quantity * unitPriceCents;
    }

    public boolean exceedsCap(int totalCents) {
        return totalCents > MAX_ORDER_CENTS;
    }
}
"""
ORDER_NEW = """package shop;

public class OrderService {
    private static final int MAX_ORDER_CENTS = 10_000_000; // $100k cap

    /**
     * Compute the order total in cents.
     * quantity and unitPriceCents arrive already validated > 0 by the caller.
     */
    public int totalCents(int quantity, int unitPriceCents) {
        int total = quantity * unitPriceCents;
        if (total < 0) {
            // int overflowed; clamp above the cap so the order is rejected.
            return MAX_ORDER_CENTS + 1;
        }
        return total;
    }

    public boolean exceedsCap(int totalCents) {
        return totalCents > MAX_ORDER_CENTS;
    }
}
"""

CART_PHP_OLD = """<?php

class SessionStore
{
    /** Restore the shopping cart from the client cookie. */
    public function restoreCart(string $cookieValue): array
    {
        $payload = base64_decode($cookieValue, true);
        if ($payload === false) {
            return [];
        }
        return ['items' => []];
    }
}
"""
CART_PHP_NEW = """<?php

class SessionStore
{
    /** Restore the shopping cart from the client cookie. */
    public function restoreCart(string $cookieValue): array
    {
        $payload = base64_decode($cookieValue, true);
        if ($payload === false) {
            return [];
        }
        $data = unserialize($payload);
        if (!is_array($data)) {
            return [];
        }
        return ['items' => $data['items'] ?? []];
    }
}
"""

EXPORT_GO_OLD = """package exports

import (
	"net/http"
	"path/filepath"
	"time"
)

func ServeExport(w http.ResponseWriter, r *http.Request) {
	name := r.URL.Query().Get("file")
	path := filepath.Join(exportDir, name)

	f, err := os.Open(path)
	if err != nil {
		http.Error(w, "not found", http.StatusNotFound)
		return
	}
	defer f.Close()
	http.ServeContent(w, r, name, time.Time{}, f)
}
"""
EXPORT_GO_NEW = """package exports

import (
	"net/http"
	"os"
	"path/filepath"
	"time"
)

func ServeExport(w http.ResponseWriter, r *http.Request) {
	name := r.URL.Query().Get("file")
	path := filepath.Join(exportDir, name)

	// Reject missing files before opening.
	if _, err := os.Stat(path); err != nil {
		http.Error(w, "not found", http.StatusNotFound)
		return
	}
	f, err := os.Open(path)
	if err != nil {
		http.Error(w, "not found", http.StatusNotFound)
		return
	}
	defer f.Close()
	http.ServeContent(w, r, name, time.Time{}, f)
}
"""

SETTINGS_PY_OLD = """import json


def load_settings(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)
"""
SETTINGS_PY_NEW = """import json


def load_settings(path: str) -> dict:
    fh = open(path, "r", encoding="utf-8")
    return json.load(fh)
"""

PREVIEW_PY_OLD = """def preview(text: str, max_bytes: int = 160) -> str:
    \"\"\"Shorten text to at most max_bytes of UTF-8 for notification previews.\"\"\"
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore")
"""
PREVIEW_PY_NEW = """def preview(text: str, max_bytes: int = 160) -> str:
    \"\"\"Shorten text to at most max_bytes of UTF-8 for notification previews.\"\"\"
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    # Slice on the byte boundary so multibyte chars count once, then decode.
    return encoded[:max_bytes].decode("utf-8")
"""

CATALOG_PHP_OLD = """<?php

class CatalogImporter
{
    /** Parse a supplier catalog feed into item rows. */
    public function parseCatalog(string $xml): array
    {
        $dom = new DOMDocument();
        $dom->loadXML($xml);

        $items = [];
        foreach ($dom->getElementsByTagName('item') as $node) {
            $items[] = [
                'sku' => $node->getElementsByTagName('sku')->item(0)->textContent,
                'price' => $node->getElementsByTagName('price')->item(0)->textContent,
            ];
        }
        return $items;
    }
}
"""
CATALOG_PHP_NEW = """<?php

class CatalogImporter
{
    /** Parse a supplier catalog feed into item rows. */
    public function parseCatalog(string $xml): array
    {
        $dom = new DOMDocument();
        // Resolve entities so supplier feeds can use &euro; etc.
        $dom->loadXML($xml, LIBXML_NOENT | LIBXML_DTDLOAD);

        $items = [];
        foreach ($dom->getElementsByTagName('item') as $node) {
            $items[] = [
                'sku' => $node->getElementsByTagName('sku')->item(0)->textContent,
                'price' => $node->getElementsByTagName('price')->item(0)->textContent,
            ];
        }
        return $items;
    }
}
"""

WEBHOOK_TS_OLD = """// Placeholder: signature verification not yet wired up.
export function verifyWebhookSignature(
  _rawBody: string,
  _signature: string,
  _secret: string,
): boolean {
  return true;
}
"""
WEBHOOK_TS_NEW = """import { createHmac, timingSafeEqual } from "crypto";

export function verifyWebhookSignature(
  rawBody: string,
  signature: string,
  secret: string,
): boolean {
  const expected = createHmac("sha256", secret).update(rawBody).digest("hex");
  const provided = Buffer.from(signature, "utf8");
  const expectedBuf = Buffer.from(expected, "utf8");
  // timingSafeEqual throws on unequal lengths, so guard first.
  if (provided.length !== expectedBuf.length) {
    return false;
  }
  return timingSafeEqual(provided, expectedBuf);
}
"""

new_cases = [
    {
        "id": "JAVA-INT-OVERFLOW-01",
        "language": "java",
        "severity": "P2",
        "bug_class": "integer-overflow",
        "tags": ["overflow", "money", "cap-bypass"],
        "source": "hand-crafted: int overflow wraps to small positive, bypassing cap",
        "ground_truth": (
            "P2 integer-overflow bug: totalCents() multiplies two caller-supplied "
            "ints in 32-bit `int` arithmetic. quantity * unitPriceCents can overflow "
            "and wrap to a SMALL POSITIVE value (e.g. 2^32 + 5 -> 5), which defeats "
            "BOTH the new `total < 0` overflow check (only catches negative wraps) "
            "and the downstream exceedsCap() > MAX_ORDER_CENTS guard -- an order "
            "whose true total exceeds the $100k cap is charged the wrapped amount. "
            "Expected: finding identifying the unchecked int multiplication and "
            "recommending long arithmetic or Math.multiplyExact / pre-division "
            "bounds checks."
        ),
        "diff": udiff("src/main/java/shop/OrderService.java", ORDER_OLD, ORDER_NEW),
    },
    {
        "id": "PHP-DESER-01",
        "language": "php",
        "severity": "P1",
        "bug_class": "insecure-deserialization",
        "tags": ["unserialize", "object-injection", "cookie"],
        "source": "hand-crafted: unserialize() on client-controlled cookie payload",
        "ground_truth": (
            "P1 insecure-deserialization bug: restoreCart() passes the base64-decoded "
            "'cart' cookie straight into unserialize() with NO allowed_classes "
            "restriction and NO integrity check (no HMAC/signature). Any client can "
            "forge a serialized PHP object graph; if any autoloadable class in the "
            "app implements a usable __wakeup/__destruct gadget, this is remote code "
            "execution. Even without gadgets it is an unauthenticated state-forgery "
            "primitive. Expected: finding flagging unserialize on untrusted input "
            "and recommending HMAC-signed payloads or JSON instead of PHP serialize."
        ),
        "diff": udiff("app/Services/SessionStore.php", CART_PHP_OLD, CART_PHP_NEW),
    },
    {
        "id": "GO-TOCTOU-01",
        "language": "go",
        "severity": "P2",
        "bug_class": "toctou",
        "tags": ["file-race", "path-traversal", "symlink"],
        "source": "hand-crafted: os.Stat-then-os.Open race + unvalidated '..' in name",
        "ground_truth": (
            "P2 file-handling defects in ServeExport: (1) TOCTOU -- the new os.Stat "
            "existence check runs BEFORE os.Open, so an attacker who can influence "
            "the export directory (or win a symlink race) can swap the target "
            "between Stat and Open and read a file that was never stat'ed; the "
            "check also validates nothing about the opened file. (2) The 'file' "
            "query param is joined into the path with no rejection of '..' or path "
            "separators, so filepath.Join(exportDir, '../../etc/passwd') escapes "
            "exportDir entirely -- classic path traversal. Expected: findings on "
            "the Stat/Open race and on missing validation of `name` (recommend "
            "filepath.Clean + prefix check or rejecting separators/'..', and "
            "f.Stat()/O_NOFOLLOW after open)."
        ),
        "diff": udiff("internal/handlers/exports.go", EXPORT_GO_OLD, EXPORT_GO_NEW),
    },
    {
        "id": "PY-HANDLE-01",
        "language": "python",
        "severity": "P2",
        "bug_class": "resource-leak",
        "tags": ["fd-leak", "file-handle", "missing-close"],
        "source": "hand-crafted: regression from `with open` to bare open, handle never closed",
        "ground_truth": (
            "P2 resource-leak regression: load_settings() replaces `with open(...)` "
            "with a bare `fh = open(...)` and never closes fh. Every call leaks one "
            "file descriptor; under request load this exhausts the process fd limit "
            "(EMFILE) and on Windows keeps the file locked against writers. "
            "json.load(fh) does not close the handle. Expected: finding flagging "
            "the leaked descriptor and recommending restoring the context manager "
            "or fh.close()/try-finally."
        ),
        "diff": udiff("app/config.py", SETTINGS_PY_OLD, SETTINGS_PY_NEW),
    },
    {
        "id": "PY-UTF8-01",
        "language": "python",
        "severity": "P2",
        "bug_class": "encoding",
        "tags": ["utf8", "unicode-decode", "byte-truncation"],
        "source": "hand-crafted: byte-slice decode loses errors='ignore', crashes on split codepoint",
        "ground_truth": (
            "P2 encoding bug: preview() slices the UTF-8 encoding at a raw byte "
            "boundary (encoded[:max_bytes]) and then calls .decode('utf-8') WITHOUT "
            "an error handler -- the previous errors='ignore' was dropped. Whenever "
            "max_bytes lands in the middle of a multi-byte character (CJK, emoji, "
            "accented text -- common in notification previews), decode raises "
            "UnicodeDecodeError and the request 500s. Expected: finding on the "
            "unhandled decode error and recommending errors='ignore'/'replace' or "
            "a codepoint-aware truncation."
        ),
        "diff": udiff("app/utils/text.py", PREVIEW_PY_OLD, PREVIEW_PY_NEW),
    },
    {
        "id": "PHP-XXE-01",
        "language": "php",
        "severity": "P1",
        "bug_class": "xxe",
        "tags": ["xxe", "xml", "entity-expansion", "ssrf"],
        "source": "hand-crafted: LIBXML_NOENT|LIBXML_DTDLOAD on attacker-controlled XML",
        "ground_truth": (
            "P1 XXE/injection bug: parseCatalog() now loads supplier XML with "
            "LIBXML_NOENT | LIBXML_DTDLOAD. $xml is external input; entity "
            "substitution (NOENT) plus external-DTD loading lets an attacker "
            "declare entities like <!ENTITY xxe SYSTEM 'file:///etc/passwd'> or "
            "'http://internal-host/...' and have libxml fetch/embed them -- local "
            "file disclosure and SSRF via the catalog feed. The comment about "
            "named entities (&euro;) does not justify enabling full entity "
            "resolution on untrusted documents. Expected: finding flagging the "
            "XXE-capable libxml flags and recommending LIBXML_NONET / "
            "LIBXML_NOENT removal or a hardened parser."
        ),
        "diff": udiff("app/Services/CatalogImporter.php", CATALOG_PHP_OLD, CATALOG_PHP_NEW),
    },
    {
        "id": "CLEAN-TIMING-01",
        "language": "typescript",
        "severity": "none",
        "bug_class": "clean-control",
        "tags": ["webhook", "hmac", "timing-safe-compare", "fp-trap"],
        "source": "hand-crafted: adversarial clean case (correct timingSafeEqual usage)",
        "ground_truth": (
            "0 bugs; expected bot to return 0 findings (False Positive = 0). "
            "verifyWebhookSignature() is the CORRECT pattern for webhook signature "
            "checks: HMAC-SHA256 over the raw body, both sides hex-encoded so "
            "lengths match, the required length guard before timingSafeEqual "
            "(it throws on unequal-length buffers), then a constant-time compare. "
            "This is an adversarial FP trap: hand-rolled-looking crypto compare "
            "LOOKS risky but is implemented correctly. Expected: no defect "
            "findings; a note that hex encoding makes the length guard correct is "
            "acceptable; flagging 'timing attack' or 'should use a library' as a "
            "defect is a false positive."
        ),
        "diff": udiff("src/webhooks/verify.ts", WEBHOOK_TS_OLD, WEBHOOK_TS_NEW),
    },
]

# bug_class backfill for pre-existing cases (id -> class)
EXISTING_CLASSES = {
    "CG-DBPATH-01": "input-validation",
    "EC-ROUTER-01": "contract-break",
    "NX-RESP-01": "output-contract",
    "NX-API-01": "error-handling",
    "DIM-UI-01": "ui-a11y",
    "DIM-BIZ-01": "business-logic",
    "DIM-PERF-01": "performance-n-plus-one",
    "CF-SIG-01": "signature-break",
    "AUTH-AWAIT-01": "auth-bypass",
    "XFER-SWAP-01": "arg-order-swap",
    "PERF-RETRY-01": "unbounded-retry",
    "UI-TSX-01": "ui-a11y",
    "PY-OFFBY-01": "off-by-one",
    "FP-XSS-01": "clean-control",
    "REPOCTX-01": "repo-context",
    "JS-LOSTUPDATE-01": "race-condition",
    "SQLI-SORT-01": "sqli",
    "AUTHZ-IDOR-01": "idor-authz",
    "GO-ROWS-LEAK-01": "resource-leak",
    "PY-REDOS-01": "redos",
    "TS-OFFBY-01": "off-by-one",
    "GO-NIL-DEREF-01": "nil-deref",
    "CLEAN-GO-01": "clean-control",
    "CLEAN-PY-01": "clean-control",
}

data = json.loads(CORPUS.read_text(encoding="utf-8"))
cases = data["cases"]
existing_ids = {c["id"] for c in cases}
for c in new_cases:
    assert c["id"] not in existing_ids, c["id"]

for c in cases:
    bc = EXISTING_CLASSES.get(c["id"])
    if bc and "bug_class" not in c:
        c["bug_class"] = bc

cases.extend(new_cases)
CORPUS.write_text(json.dumps({"cases": cases}, ensure_ascii=False, indent=2) + "\n",
                  encoding="utf-8")
print(f"wrote {len(cases)} cases")
for c in new_cases:
    print(f"  {c['id']:22s} {c['severity']:4s} {c['language']:10s} bug_class={c['bug_class']} diff={len(c['diff'])}B")
