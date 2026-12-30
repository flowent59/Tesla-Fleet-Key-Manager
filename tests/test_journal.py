"""Log tab: every message has a French text, and English stays available."""
from __future__ import annotations

import ast
import logging
import re

import pytest

import journal
from conftest import APP_DIR

PLACEHOLDER = re.compile(r"%[sdor]")


def _messages():
    for path in sorted(APP_DIR.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "logger"
                    and node.args):
                message = node.args[0]
                assert isinstance(message, ast.Constant), f"{path.name}:{node.lineno}"
                yield message.value


def test_every_log_message_has_a_french_text():
    assert [m for m in _messages() if m not in journal.FRENCH] == []


@pytest.mark.parametrize("english", sorted(journal.FRENCH))
def test_french_keeps_the_same_placeholders(english):
    assert PLACEHOLDER.findall(journal.FRENCH[english]) == PLACEHOLDER.findall(english)


@pytest.mark.parametrize(("language", "expected"), [
    ("auto", "Clé : celle de Home Assistant"),
    ("fr", "Clé : celle de Home Assistant"),
    ("en", "Key: read from Home Assistant"),
])
def test_language_of_the_log(monkeypatch, language, expected):
    monkeypatch.setenv("LANGUAGE", language)
    record = logging.LogRecord("x", logging.WARNING, __file__, 1, "Key: %s",
                               ("read from Home Assistant",), None)
    written = journal.Readable().filter(record)
    assert written.getMessage() == expected
    assert written.level == "warn"
    assert record.getMessage() == "Key: read from Home Assistant"  # other handlers
