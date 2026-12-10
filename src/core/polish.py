"""Opt-in mechanical rewrites of a translation that keep its block structure."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

# kr-style P14: an English-style comma after a Korean connective ending.
_CONNECTIVE_COMMA = re.compile(
    r"(?<=하고|되고|이며|하며|지만|면서|아서|어서|으며),(?=\s)"
)


def remove_connective_commas(
    text: str, protected: Iterable[str] = ()
) -> tuple[str, int]:
    """Drop a comma after a connective ending; return the text and the count.

    Only the comma goes, so lines are never joined or split. A comma inside a
    ``protected`` phrase (a glossary translation) stays.
    """
    keep = {
        index
        for phrase in protected
        if phrase
        for match in re.finditer(re.escape(phrase), text)
        for index in range(match.start(), match.end())
    }
    drop = [
        m.start() for m in _CONNECTIVE_COMMA.finditer(text) if m.start() not in keep
    ]
    for index in reversed(drop):
        text = text[:index] + text[index + 1 :]
    return text, len(drop)
