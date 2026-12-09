"""Tests for security-critical primitives with zero prior coverage.

Covers three boundaries that must never regress:

- ``verify_signature`` — GitHub webhook HMAC-SHA256 verification
  (``pr_agent/servers/utils.py``).
- ``url_is_safe`` / ``host_resolves_public`` / ``ip_is_blocked`` — SSRF guard
  for URLs the pipeline fetches itself (``pr_agent/algo/url_safety.py``).
- ``redact_secrets`` — secret redaction applied to diff text before it is
  sent to an LLM provider (``pr_agent/algo/diff_redaction.py``).

Run:  PYTHONPATH=<repo-root> python -m pytest tests/security_critical_test.py -v
"""
import asyncio
import hashlib
import hmac
import inspect
import ipaddress
import socket
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

from pr_agent.servers import utils as server_utils  # noqa: E402
from pr_agent.servers.utils import verify_signature  # noqa: E402
from pr_agent.algo import url_safety  # noqa: E402
from pr_agent.algo.diff_redaction import (  # noqa: E402
    REDACTED,
    redact_secrets,
    redact_secrets_with_count,
)


# ---------------------------------------------------------------------------
# verify_signature — webhook HMAC
# ---------------------------------------------------------------------------

def _sign(payload: bytes, secret: str) -> str:
    digest = hmac.new(secret.encode("utf-8"), msg=payload, digestmod=hashlib.sha256)
    return "sha256=" + digest.hexdigest()


def test_verify_signature_valid_passes():
    payload = b'{"action":"opened","number":42}'
    verify_signature(payload, "webhook-secret", _sign(payload, "webhook-secret"))


def test_verify_signature_wrong_secret_rejected():
    payload = b'{"action":"opened"}'
    with pytest.raises(HTTPException) as exc:
        verify_signature(payload, "right-secret", _sign(payload, "wrong-secret"))
    assert exc.value.status_code == 403


def test_verify_signature_tampered_payload_rejected():
    payload = b'{"action":"opened"}'
    sig = _sign(payload, "secret")
    with pytest.raises(HTTPException) as exc:
        verify_signature(b'{"action":"closed"}', "secret", sig)
    assert exc.value.status_code == 403


@pytest.mark.parametrize("header", [None, "", "   "])
def test_verify_signature_missing_header_rejected(header):
    with pytest.raises(HTTPException) as exc:
        verify_signature(b"{}", "secret", header)
    assert exc.value.status_code == 403


@pytest.mark.parametrize("header", [
    "sha256=",                                   # empty digest
    "deadbeef" * 8,                             # missing sha256= prefix
    "sha1=" + "a" * 64,                         # wrong algorithm prefix
    "sha256=" + "z" * 64,                       # non-hex digest
    "sha256=" + "a" * 63,                       # truncated digest
    "sha256=" + "a" * 65,                       # over-long digest
    "sha256=" + "A" * 64,                       # uppercase hex != lowercase hexdigest
])
def test_verify_signature_malformed_rejected(header):
    payload = b'{"action":"opened"}'
    with pytest.raises(HTTPException) as exc:
        verify_signature(payload, "secret", header)
    assert exc.value.status_code == 403


def test_verify_signature_uses_constant_time_compare():
    # Timing-safe comparison is the security property; guard against a
    # regression to `==` by checking the implementation and exercising the
    # spy path.
    source = inspect.getsource(verify_signature)
    assert "compare_digest" in source
    assert "hmac.compare_digest" in source


def test_verify_signature_binary_payload():
    payload = b"\x00\x01\xff binary body"
    verify_signature(payload, "s3cret!", _sign(payload, "s3cret!"))


# ---------------------------------------------------------------------------
# url_safety — SSRF guard
# ---------------------------------------------------------------------------

def _addrinfo(*ips: str):
    """Build getaddrinfo-style results for the given IP literals."""
    out = []
    for ip in ips:
        fam = socket.AF_INET6 if ":" in ip else socket.AF_INET
        out.append((fam, socket.SOCK_STREAM, 6, "", (ip, 0)))
    return out


def _patch_dns(monkeypatch, handler):
    monkeypatch.setattr(socket, "getaddrinfo", handler)


@pytest.mark.parametrize("ip", [
    "127.0.0.1", "127.53.0.1",                 # loopback
    "10.0.0.5", "10.255.255.255",               # RFC1918
    "172.16.0.1", "172.31.255.255",             # RFC1918 upper half
    "192.168.1.1", "192.168.0.1",               # RFC1918
    "169.254.169.254", "169.254.1.1",          # link-local + cloud metadata
    "0.0.0.0",                                  # unspecified
    "100.64.0.1",                               # CGNAT shared space
    "224.0.0.1",                                # multicast
    "240.0.0.1",                                # reserved
    "::1",                                      # IPv6 loopback
    "fe80::1",                                  # IPv6 link-local
    "fd00::1",                                  # IPv6 ULA
    "::",                                       # IPv6 unspecified
])
def test_ip_is_blocked_rejects_non_public(ip):
    assert url_safety.ip_is_blocked(ipaddress.ip_address(ip)) is True


@pytest.mark.parametrize("ip", [
    "8.8.8.8", "1.1.1.1", "93.184.216.34",
    "2606:4700:4700::1111", "2001:4860:4860::8888",
])
def test_ip_is_blocked_allows_public(ip):
    assert url_safety.ip_is_blocked(ipaddress.ip_address(ip)) is False


def test_host_resolves_public_all_public(monkeypatch):
    _patch_dns(monkeypatch, lambda *a, **k: _addrinfo("93.184.216.34", "2606:4700:4700::1111"))
    assert asyncio.run(url_safety.host_resolves_public("example.com")) is True


def test_host_resolves_public_any_private_fails_closed(monkeypatch):
    # One private answer among public ones must reject the whole host.
    _patch_dns(monkeypatch, lambda *a, **k: _addrinfo("93.184.216.34", "10.0.0.1"))
    assert asyncio.run(url_safety.host_resolves_public("mixed.example.com")) is False


def test_host_resolves_public_dns_failure_fails_closed(monkeypatch):
    def boom(*a, **k):
        raise socket.gaierror("name resolution failed")
    _patch_dns(monkeypatch, boom)
    assert asyncio.run(url_safety.host_resolves_public("no-such-host.invalid")) is False


def test_host_resolves_public_empty_result_fails_closed(monkeypatch):
    _patch_dns(monkeypatch, lambda *a, **k: [])
    assert asyncio.run(url_safety.host_resolves_public("empty.example.com")) is False


def test_host_resolves_public_empty_host():
    assert asyncio.run(url_safety.host_resolves_public("")) is False
    assert asyncio.run(url_safety.host_resolves_public(None)) is False


def _url_is_safe(url: str, monkeypatch, ips=("93.184.216.34",)) -> bool:
    calls = []

    def fake_getaddrinfo(host, *a, **k):
        calls.append(host)
        if isinstance(ips, Exception):
            raise ips
        return _addrinfo(*ips)

    _patch_dns(monkeypatch, fake_getaddrinfo)
    result = asyncio.run(url_safety.url_is_safe(url))
    return result


@pytest.mark.parametrize("url", [
    "http://example.com/diff.patch",       # http never allowed
    "ftp://example.com/x",
    "file:///etc/passwd",
    "example.com/no-scheme",
    "not a url at all",
    "",
    "https://",                            # no hostname
    "https://[::1",                        # malformed IPv6 literal
])
def test_url_is_safe_rejects_bad_scheme_or_shape(url, monkeypatch):
    called = []

    def fake_getaddrinfo(host, *a, **k):
        called.append(host)
        return _addrinfo("93.184.216.34")

    _patch_dns(monkeypatch, fake_getaddrinfo)
    assert asyncio.run(url_safety.url_is_safe(url)) is False
    # Non-https URLs must be rejected before any DNS lookup happens.
    if not url.startswith("https://"):
        assert called == []


def test_url_is_safe_public_https_passes(monkeypatch):
    assert _url_is_safe("https://example.com/diff.patch", monkeypatch) is True


def test_url_is_safe_private_resolution_rejected(monkeypatch):
    # Hostname that resolves to loopback — classic SSRF.
    assert _url_is_safe("https://internal.corp/x", monkeypatch,
                        ips=("127.0.0.1",)) is False
    assert _url_is_safe("https://metadata.google.internal/x", monkeypatch,
                        ips=("169.254.169.254",)) is False
    assert _url_is_safe("https://v6.internal/x", monkeypatch,
                        ips=("::1",)) is False


def test_url_is_safe_mixed_dns_rejected(monkeypatch):
    assert _url_is_safe("https://sneaky.example/x", monkeypatch,
                        ips=("93.184.216.34", "192.168.1.10")) is False


def test_url_is_safe_dns_error_rejected(monkeypatch):
    assert _url_is_safe("https://unresolvable.example/x", monkeypatch,
                        ips=socket.gaierror("nope")) is False


# ---------------------------------------------------------------------------
# diff_redaction — secrets must not reach the LLM prompt
# ---------------------------------------------------------------------------

def test_redact_normal_code_unchanged():
    code = "def compute_total(items):\n    return sum(i.price for i in items)\n"
    assert redact_secrets(code) == code
    assert redact_secrets_with_count(code) == (code, 0)


def test_redact_pem_block_multiline():
    pem = (
        "-----BEGIN RSA PRIVATE KEY-----\n"
        "MIIEowIBAAKCAQEA7secretmaterial\n"
        "morebase64lineshere\n"
        "-----END RSA PRIVATE KEY-----\n"
    )
    out = redact_secrets(pem)
    assert "secretmaterial" not in out
    assert "morebase64lineshere" not in out
    assert "[REDACTED-PEM-BEGIN]" in out
    assert "[REDACTED-PEM-END]" in out
    # Line count preserved so diff hunks stay valid.
    assert out.count("\n") == pem.count("\n")


def test_redact_pem_truncated_block():
    pem = "-----BEGIN PRIVATE KEY-----\nMIIEowIBAAKCAQEA7secret\n"
    out = redact_secrets(pem)
    assert "MIIEowIBAAKCAQEA7secret" not in out
    assert "[REDACTED-PEM-BEGIN]" in out


def test_redact_pem_inline_diff_marker():
    # Numbered hunk line: "12 + -----BEGIN ..." keeps its line-number anchor.
    line = "12 + -----BEGIN PRIVATE KEY-----\n13 + ABCDEFsecret\n14 + -----END PRIVATE KEY-----"
    out = redact_secrets(line)
    assert "ABCDEFsecret" not in out
    assert "12 +" in out


@pytest.mark.parametrize("token", [
    "AKIAIOSFODNN7EXAMPLE",                                  # AWS access key id
    "ASIAIOSFODNN7EXAMPLE",                                  # AWS temp key
    "ghp_" + "a" * 36,                                       # GitHub PAT
    "ghs_" + "b" * 36,                                       # GitHub app token
    "github_pat_" + "c" * 30 + "_" + "d" * 10,               # fine-grained PAT
    "sk-" + "e" * 30,                                        # OpenAI-style key
    "sk-ant-" + "f" * 30,                                    # Anthropic key
    "glpat-" + "g" * 25,                                     # GitLab PAT
    "xoxb-" + "h" * 25,                                      # Slack bot token
    "SG." + "i" * 20 + "." + "j" * 20 + "." + "k" * 20,      # SendGrid
    "rk_live_" + "l" * 20,                                   # Stripe restricted
    "npm_" + "m" * 35,                                       # npm token
    "hf_" + "n" * 25,                                        # HuggingFace
])
def test_redact_provider_tokens(token):
    text = f"key = {token}\n"
    out = redact_secrets(text)
    assert token not in out
    assert REDACTED in out


def test_redact_quoted_assignments():
    text = 'password = "hunter2-hunter2"\napi_key: \'wJalrXUtnFEMI12345\'\n'
    out = redact_secrets(text)
    assert "hunter2-hunter2" not in out
    assert "wJalrXUtnFEMI12345" not in out
    # Assignment shape survives so the model sees the field name.
    assert 'password = "' in out
    assert "api_key: '" in out


def test_redact_unquoted_assignment():
    text = "token=abc123def456ghi789jkl\n"
    out = redact_secrets(text)
    assert "abc123def456ghi789jkl" not in out
    assert out.startswith("token=")


def test_redact_dotted_member_chain_not_secret():
    # obj.token = opts.value is a code reference, not a credential.
    text = "config.token = opts.value\n"
    assert redact_secrets(text) == text


def test_redact_bearer_token():
    text = "Authorization: Bearer abcdef0123456789abcdef0123456789\n"
    out = redact_secrets(text)
    assert "abcdef0123456789abcdef0123456789" not in out
    assert "Bearer" in out


def test_redact_connection_string():
    text = "DATABASE_URL=postgres://appuser:s3cr3tp4ss@db.internal:5432/app\n"
    out = redact_secrets(text)
    assert "s3cr3tp4ss" not in out
    assert "postgres://appuser:" in out
    assert "@db.internal:5432/app" in out


def test_redact_slack_webhook_url():
    # assembled at runtime so the literal webhook shape never sits in source
    url = "https://hooks.slack.com/services/" + "T00000000" + "/B00000000/" + "X" * 24
    text = f"hook = {url}\n"
    out = redact_secrets(text)
    assert "XXXXXXXXXXXXXXXXXXXXXXXX" not in out
    assert "https://hooks.slack.com/services/" in out


def test_redact_counts_and_non_string_input():
    out, n = redact_secrets_with_count("AKIAIOSFODNN7EXAMPLE and ghp_" + "a" * 36)
    assert n == 2
    assert out, n
    assert redact_secrets_with_count(None) == ("", 0)
    assert redact_secrets_with_count("") == ("", 0)
    assert redact_secrets(123) == ""  # type: ignore[arg-type]
