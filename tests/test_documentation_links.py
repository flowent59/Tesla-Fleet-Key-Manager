"""Keep setup guide links navigable after files or headings move."""

from __future__ import annotations

import re
import unicodedata
from urllib.parse import unquote, urlsplit

import pytest

from conftest import ADDON_DIR, REPO_ROOT

DOCS = [
    REPO_ROOT / "README.md",
    REPO_ROOT / "CONFIGURATION.md",
    REPO_ROOT / "CONTRIBUTING.md",
    REPO_ROOT / "RELEASING.md",
    REPO_ROOT / "TESTS_MANUELS.md",
    ADDON_DIR / "DOCS.md",
]
LINK = re.compile(r"!?(?:\[[^\]]*\])\(([^)]+)\)")
HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*$", re.M)


def _slug(label: str) -> str:
    label = unicodedata.normalize("NFKD", label)
    label = "".join(char for char in label if not unicodedata.combining(char))
    label = re.sub(r"[^\w -]", "", label.lower()).strip()
    return re.sub(r"[ -]+", "-", label)


@pytest.mark.parametrize("document", DOCS, ids=lambda path: path.name)
def test_local_markdown_links(document):
    content = document.read_text(encoding="utf-8")
    for target in LINK.findall(content):
        url = urlsplit(target.strip())
        if url.scheme or url.netloc or target.startswith("#") and not url.path:
            if not url.path and url.fragment:
                linked = document
            else:
                continue
        else:
            linked = (document.parent / unquote(url.path)).resolve()
        assert linked.exists(), f"{document}: missing {target}"
        if url.fragment and linked.is_file() and linked.suffix.lower() == ".md":
            headings = {_slug(label) for label in HEADING.findall(
                linked.read_text(encoding="utf-8")
            )}
            assert unquote(url.fragment) in headings, (
                f"{document}: missing heading {target}"
            )
