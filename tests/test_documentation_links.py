"""Keep setup guide links navigable after files or headings move."""

from __future__ import annotations

import hashlib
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
    REPO_ROOT / "docs" / "reference.md",
]
LINK = re.compile(r"!?(?:\[[^\]]*\])\(([^)]+)\)")
HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*$", re.M)


def _slug(label: str) -> str:
    """Anchor made by GitHub: accents are kept, each space becomes a hyphen."""
    label = unicodedata.normalize("NFC", label)
    return re.sub(r"[^\w -]", "", label.lower()).strip().replace(" ", "-")


@pytest.mark.parametrize("name", ["DOCS.md", "README.md"])
def test_files_shown_by_home_assistant_have_no_relative_link(name):
    """Home Assistant renders them itself: a relative link would lead nowhere."""
    for target in LINK.findall((ADDON_DIR / name).read_text(encoding="utf-8")):
        assert target.startswith(("https://", "#")), target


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


def test_links_to_the_app_page_use_its_slug():
    """The Supervisor prefixes the slug with a hash of the repository URL."""
    prefix = hashlib.sha1(
        b"https://github.com/flowent59/tesla-fleet-key-manager").hexdigest()[:8]
    for name in ("README.md", "CONFIGURATION.md", "tesla_fleet_key_manager/DOCS.md"):
        text = (REPO_ROOT / name).read_text(encoding="utf-8")
        assert re.findall(r"supervisor_ingress/\?addon=(\w+)", text) == [
            f"{prefix}_tesla_fleet_key_manager"], name
