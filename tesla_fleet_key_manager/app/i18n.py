"""Simple JSON-based i18n loader for Tesla Fleet Key Manager."""
from __future__ import annotations

import json
import logging
from functools import lru_cache
from pathlib import Path
from typing import Dict, List

logger = logging.getLogger(__name__)

TRANSLATIONS_DIR = Path(__file__).parent / "translations"
DEFAULT_LANG = "en"
SUPPORTED_LANGS = ["en", "fr"]


@lru_cache(maxsize=16)
def load_language(lang: str) -> Dict[str, str]:
    """Load a translation dictionary by language code."""
    code = (lang or DEFAULT_LANG).lower()
    if code == "auto" or code not in SUPPORTED_LANGS:
        code = DEFAULT_LANG

    path = TRANSLATIONS_DIR / f"{code}.json"
    if not path.exists():
        logger.warning("Translation file missing: %s — falling back to %s", path, DEFAULT_LANG)
        path = TRANSLATIONS_DIR / f"{DEFAULT_LANG}.json"

    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # pragma: no cover
        logger.exception("Failed to load translations %s: %s", path, exc)
        return {}


def resolve_language(requested: str, accept_language: str | None = None) -> str:
    """Resolve a language code from user config and Accept-Language header."""
    if requested and requested != "auto" and requested in SUPPORTED_LANGS:
        return requested

    if accept_language:
        # Take first language tag, strip region
        primary = accept_language.split(",")[0].strip().split("-")[0].lower()
        if primary in SUPPORTED_LANGS:
            return primary

    return DEFAULT_LANG


def available_languages() -> List[str]:
    return list(SUPPORTED_LANGS)