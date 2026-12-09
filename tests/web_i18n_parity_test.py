"""Smoke check: the en/vi I18N dictionaries stay in parity.

The dashboard frontend is split into ``web/feature/<name>/*.js`` modules;
the dictionaries live in ``feature/core/i18n.js`` and ``t("...")`` lookups
may appear in any feature file. Regex extraction only — this asserts
key-set equality between the two locale blocks and that every literal
``t("...")`` lookup resolves to a real ``en`` key. Dynamic keys built by
concatenation (``t("prefix." + x)``) are skipped.
"""

import re
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "web"
I18N_JS = WEB / "feature" / "core" / "i18n.js"
FEATURE_JS = sorted((WEB / "feature").rglob("*.js"))

_KEY_RE = re.compile(r'"((?:[^"\\]|\\.)*)"\s*:')
_T_CALL_RE = re.compile(r'\bt\(\s*"([^"]+)"')


def _dict_keys(text: str, start: str, end: str) -> set:
    i = text.index(start)
    j = text.index(end, i)
    return set(_KEY_RE.findall(text[i:j]))


def _load():
    text = I18N_JS.read_text(encoding="utf-8")
    en = _dict_keys(text, "  en: {", "  vi: {")
    vi = _dict_keys(text, "  vi: {", "\n};")
    all_js = "\n".join(p.read_text(encoding="utf-8") for p in FEATURE_JS)
    return all_js, en, vi


def test_feature_files_exist():
    assert I18N_JS.is_file(), f"missing {I18N_JS}"
    assert len(FEATURE_JS) >= 10, "web/feature/**/*.js modules missing"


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
