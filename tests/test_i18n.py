"""Translation files and language resolution."""
from __future__ import annotations

import json
import re

import pytest

import i18n
from conftest import APP_DIR

TEMPLATE = APP_DIR / "templates" / "dashboard.html"
APP_JS = APP_DIR / "static" / "js" / "app.js"


def _load(lang: str) -> dict[str, str]:
    return json.loads((i18n.TRANSLATIONS_DIR / f"{lang}.json").read_text(encoding="utf-8"))


def test_every_supported_language_has_a_file():
    for lang in i18n.SUPPORTED_LANGS:
        assert (i18n.TRANSLATIONS_DIR / f"{lang}.json").is_file(), lang


def test_no_orphan_translation_files():
    files = {p.stem for p in i18n.TRANSLATIONS_DIR.glob("*.json")}
    assert files == set(i18n.SUPPORTED_LANGS)


@pytest.mark.parametrize("lang", i18n.SUPPORTED_LANGS)
def test_same_keys_as_default_language(lang):
    assert set(_load(lang)) == set(_load(i18n.DEFAULT_LANG))


@pytest.mark.parametrize("lang", i18n.SUPPORTED_LANGS)
def test_values_are_non_empty_strings(lang):
    for key, value in _load(lang).items():
        assert isinstance(value, str) and value.strip(), f"{lang}:{key}"


def test_keys_used_by_ui_exist():
    used = set(re.findall(r'data-i18n="([a-z_]+)"', TEMPLATE.read_text(encoding="utf-8")))
    used |= set(re.findall(r"\bt\.([a-z_]+)", TEMPLATE.read_text(encoding="utf-8")))
    # Literal keys only: t("key_state_" + state) is a prefix, covered elsewhere.
    used |= set(re.findall(r'(?<![\w.])t\("([a-z_]*[a-z])"', APP_JS.read_text(encoding="utf-8")))
    assert used, "no translation keys found, regex out of date?"
    missing = used - set(_load(i18n.DEFAULT_LANG))
    assert not missing


def test_no_unused_text():
    code = "".join(path.read_text(encoding="utf-8")
                   for path in (TEMPLATE, APP_JS, *APP_DIR.glob("*.py")))
    words = set(re.findall(r"[a-z][a-z0-9_]*", code))
    prefixes = tuple(word for word in words if word.count("_") and word.endswith("_"))
    unused = {key for key in _load(i18n.DEFAULT_LANG)
              if key not in words and not key.startswith(prefixes)}
    assert not unused


@pytest.mark.parametrize(
    ("requested", "accept", "expected"),
    [
        ("fr", "en-US", "fr"),
        ("auto", "fr-FR,fr;q=0.9,en;q=0.8", "fr"),
        ("auto", "de-DE", "en"),
        ("auto", None, "en"),
        ("xx", None, "en"),
    ],
)
def test_resolve_language(requested, accept, expected):
    assert i18n.resolve_language(requested, accept) == expected
