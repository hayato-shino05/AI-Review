"""Smoke check: the en/vi I18N dictionaries in web/app.js stay in parity.

Regex extraction only — this asserts key-set equality between the two locale
blocks and that every literal ``t("...")`` lookup resolves to a real ``en``
key. Dynamic keys built by concatenation (``t("prefix." + x)``) are skipped.
"""

import re
from pathlib import Path

APP_JS = Path(__file__).resolve().parents[1] / "web" / "app.js"

_KEY_RE = re.compile(r'"((?:[^"\\]|\\.)*)"\s*:')
_T_CALL_RE = re.compile(r'\bt\(\s*"([^"]+)"')


def _dict_keys(text: str, start: str, end: str) -> set:
    i = text.index(start)
    j = text.index(end, i)
    return set(_KEY_RE.findall(text[i:j]))


def _load():
    text = APP_JS.read_text(encoding="utf-8")
    en = _dict_keys(text, "  en: {", "  vi: {")
    vi = _dict_keys(text, "  vi: {", "\n};")
    return text, en, vi


def test_app_js_exists():
    assert APP_JS.is_file(), f"missing {APP_JS}"


def test_en_vi_key_parity():
    _text, en, vi = _load()
    only_en = sorted(en - vi)
    only_vi = sorted(vi - en)
    assert not only_en and not only_vi, (
        f"i18n key drift — en-only: {only_en}, vi-only: {only_vi}")


def test_literal_t_calls_resolve_in_en():
    text, en, _vi = _load()
    used = {k for k in _T_CALL_RE.findall(text) if not k.endswith(".")}
    missing = sorted(used - en)
    assert not missing, f"t() keys missing from en dict: {missing}"
