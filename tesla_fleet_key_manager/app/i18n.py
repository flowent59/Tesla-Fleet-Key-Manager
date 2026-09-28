"""Simple JSON-based i18n loader for Tesla Fleet Key Manager."""
from __future__ import annotations

import json
import logging
from functools import lru_cache
from pathlib import Path

logger = logging.getLogger(__name__)

TRANSLATIONS_DIR = Path(__file__).parent / "translations"
DEFAULT_LANG = "en"
SUPPORTED_LANGS = ["en", "fr"]


@lru_cache(maxsize=16)
def _read(code: str) -> dict[str, str]:
    path = TRANSLATIONS_DIR / f"{code}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.error("Cannot load translations %s (%s)", path.name, type(exc).__name__)
        return {}
    return {k: v for k, v in data.items() if isinstance(v, str) and v.strip()}


def load_language(lang: str) -> dict[str, str]:
    """Translations for ``lang``; any missing key falls back to the default language."""
    code = (lang or DEFAULT_LANG).lower()
    if code == "auto" or code not in SUPPORTED_LANGS:
        code = DEFAULT_LANG
    merged = dict(_read(DEFAULT_LANG))
    if code != DEFAULT_LANG:
        merged.update(_read(code))
    return merged


def parse_accept_language(header: str | None) -> list[str]:
    """Primary language subtags by decreasing preference (RFC 9110 q-values).

    ``"de-CH, fr;q=0.8, en;q=0.9, *;q=0.1"`` -> ``["de", "en", "fr"]``;
    entries with q=0, ``*`` and malformed ones are ignored.
    """
    if not header:
        return []
    ranked: list[tuple[float, int, str]] = []
    for index, part in enumerate(header.split(",")[:32]):
        pieces = [p.strip() for p in part.split(";")]
        tag = pieces[0].lower()
        if not tag or tag == "*" or not all(c.isalnum() or c == "-" for c in tag):
            continue
        quality = 1.0
        for param in pieces[1:]:
            name, _, value = param.partition("=")
            if name.strip().lower() == "q":
                try:
                    quality = float(value)
                except ValueError:
                    quality = -1.0
        if not 0 < quality <= 1:
            continue
        ranked.append((-quality, index, tag.split("-")[0]))
    ordered: list[str] = []
    for _, _, primary in sorted(ranked):
        if primary not in ordered:
            ordered.append(primary)
    return ordered


def resolve_language(requested: str, accept_language: str | None = None) -> str:
    """Resolve a language code from user config and Accept-Language header.

    Home Assistant does not tell add-ons the user's language: the browser's
    Accept-Language (sent through Ingress) is the best available signal.
    """
    if requested and requested != "auto" and requested in SUPPORTED_LANGS:
        return requested
    for primary in parse_accept_language(accept_language):
        if primary in SUPPORTED_LANGS:
            return primary
    return DEFAULT_LANG


def available_languages() -> list[str]:
    return list(SUPPORTED_LANGS)
