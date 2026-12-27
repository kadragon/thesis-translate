"""Check that a translation keeps the source's paragraph and page structure."""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, TypedDict

from src.utils.text_file import read_text

if TYPE_CHECKING:
    from collections.abc import Iterator

PAGE_MARKER = re.compile(r"^p\.\d+$")
_PREAMBLE = "(before first page marker)"
_HANGUL = re.compile(r"[\uac00-\ud7a3]")
# Korean runs ~0.5-0.6x the English character count; far below hints at omission.
_MIN_RATIO = 0.3
_MIN_SOURCE_CHARS = 150
# Thousands-grouped numbers stay whole; other commas (citation lists) split.
_NUMBER = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?(?!\d)|\d+(?:\.\d+)?")
_PERCENT_EXPRESSION = re.compile(
    rf"(?<!\d)(?P<number>[+\-\u2212]?(?:{_NUMBER.pattern}|\.\d+))\s*"
    r"(?:(?P<point>(?:%|퍼센트)p(?![a-z])|percentage\s+points?\b"
    r"|(?:%|퍼센트)\s*포인트)"
    r"|%|퍼센트|percent\b)",
    re.IGNORECASE,
)
_REFERENCE_SUFFIX = r"(?:[.-]\d+)*+"
# Only attach a letter to a numeric component, never to a Roman word prefix.
_TABLE_END = r"(?:(?<=\d)(?:[A-Za-z]\b|\([A-Za-z]\))|\b)"
# A compact en dash can be part of an identifier just like a hyphen.
_REFERENCE_SEPARATORS = str.maketrans(
    "\u2010\u2011\u2012\u2013\u2014\u2212\u223c\u301c\uff5e", "--~-~~~~~"
)
_RANGE_START = re.compile(r"(?:\s*[-~]\s*|\s+(?i:to|through)\s+)(?:\d|[IVXLC]+\b)")
_LIST_ITEM_START = r"\s*(?i:,\s*(?:and\b)?|and\b|&)\s*(\d+(?:\.\d+)*+"
_LIST_ITEM = {
    "그림": re.compile(_LIST_ITEM_START + r"\b)"),
    "표": re.compile(_LIST_ITEM_START + _TABLE_END + ")"),
}
# Capture the plural suffix separately: "Figures 1-3" denotes a range.
_FIGURE_REFS = (
    # Any case for the word; Roman numerals stay uppercase so "table civil" is no ref.
    (
        re.compile(
            # A period after the full word can start a new sentence ("figure. I").
            r"\b(?!(?i:figures?)\.\s*[IVXLC])"
            # In "the figures I drew" and "a figure I've drawn", I is a pronoun.
            # "figures I and II" starts a list, even with a lowercase connector.
            r"(?!figures?\s+I"
            r"(?!\s+(?:and|or|to|through)\s+[IVXLC]+\b)"
            r"(?:\s+[a-z]|['\u2019][a-z]))"
            r"(?i:fig(?:ure)?(s?))\.?\s*"
            # Keep compact Fig.2a labels. Roman numerals need a separator.
            rf"(\d+{_REFERENCE_SUFFIX}|(?<=[.\s])[IVXLC]+{_REFERENCE_SUFFIX}\b)"
        ),
        "그림",
    ),
    (
        re.compile(
            rf"\b(?i:table(s?))\s+((?:\d+|[IVXLC]+){_REFERENCE_SUFFIX}{_TABLE_END})"
        ),
        "표",
    ),
)


def read_blocks(path: str) -> list[str]:
    """Return the non-empty lines of a file, stripped."""
    lines = read_text(Path(path)).splitlines()
    return [line.strip() for line in lines if line.strip()]


def _segments(blocks: list[str]) -> list[tuple[str, int]]:
    segments: list[tuple[str, int]] = [(_PREAMBLE, 0)]
    for block in blocks:
        if PAGE_MARKER.match(block):
            segments.append((block, 0))
        else:
            label, count = segments[-1]
            segments[-1] = (label, count + 1)
    return segments


def find_misalignments(source: list[str], translation: list[str]) -> list[str]:
    """Return human-readable differences; an empty list means aligned."""
    source_segments = _segments(source)
    translation_segments = _segments(translation)

    source_markers = [label for label, _ in source_segments[1:]]
    translation_markers = [label for label, _ in translation_segments[1:]]
    if source_markers != translation_markers:
        return [
            f"page markers differ: source [{', '.join(source_markers)}], "
            f"translation [{', '.join(translation_markers)}]"
        ]

    return [
        f"{label}: source has {source_count} paragraphs, "
        f"translation has {translation_count}"
        for (label, source_count), (_, translation_count) in zip(
            source_segments, translation_segments, strict=True
        )
        if source_count != translation_count
    ]


def find_translation_problems(source: list[str], translation: list[str]) -> list[str]:
    """Check alignment and require at least one paragraph for delivery or export."""
    problems = find_misalignments(source, translation)
    if not problems and all(PAGE_MARKER.fullmatch(block) for block in translation):
        return ["번역문에 문단이 없습니다."]
    return problems


def _labeled(blocks: list[str]) -> Iterator[tuple[str, int, str]]:
    """Yield ``(page label, paragraph number, block)`` for non-marker blocks."""
    label, index = _PREAMBLE, 0
    for block in blocks:
        if PAGE_MARKER.match(block):
            label, index = block, 0
            continue
        index += 1
        yield label, index, block


def _labeled_pairs(
    source: list[str], translation: list[str]
) -> Iterator[tuple[str, int, str, str]]:
    """Yield ``(label, number, source, translation)``; assumes aligned lists."""
    for (label, index, src), dst in zip(
        _labeled(source),
        (block for block in translation if not PAGE_MARKER.match(block)),
        strict=False,
    ):
        yield label, index, src, dst


def find_untranslated(translation: list[str]) -> list[str]:
    """Return ``"<page> #<n>: <text>"`` for paragraphs containing no Hangul."""
    return [
        f"{label} #{index}: {block[:60]}"
        for label, index, block in _labeled(translation)
        if not _HANGUL.search(block)
    ]


def find_length_outliers(source: list[str], translation: list[str]) -> list[str]:
    """Return ``"<page> #<n>: ratio <r>: <source>"`` for suspiciously short blocks.

    Assumes the two block lists are already aligned.
    """
    found: list[str] = []
    for label, index, src, dst in _labeled_pairs(source, translation):
        if len(src) < _MIN_SOURCE_CHARS:
            continue
        ratio = len(dst) / len(src)
        if ratio < _MIN_RATIO:
            found.append(f"{label} #{index}: ratio {ratio:.2f}: {src[:60]}")
    return found


def find_number_mismatches(source: list[str], translation: list[str]) -> list[str]:
    """Return blocks where a source number (value, year, citation) is missing.

    Numbers are compared as multisets, since Korean word order may move them.
    Extra numbers alone are fine (``ten`` is often written ``10`` in Korean);
    they are listed only next to a missing one, where they hint at a typo.
    Assumes the two block lists are already aligned.
    """
    found: list[str] = []
    for label, index, src, dst in _labeled_pairs(source, translation):
        src_numbers = Counter(_NUMBER.findall(src))
        dst_numbers = Counter(_NUMBER.findall(dst))
        if not src_numbers - dst_numbers:
            continue
        missing = ", ".join((src_numbers - dst_numbers).elements())
        extra = ", ".join((dst_numbers - src_numbers).elements())
        found.append(
            f"{label} #{index}: missing [{missing}], extra [{extra}]: {src[:60]}"
        )
    return found


def _percent_expressions(block: str) -> dict[tuple[str, str], list[str]]:
    expressions: dict[tuple[str, str], list[str]] = {}
    for match in _PERCENT_EXPRESSION.finditer(block):
        unit = "%p" if match["point"] else "%"
        expressions.setdefault((match["number"], unit), []).append(match[0])
    return expressions


def find_percent_unit_mismatches(
    source: list[str], translation: list[str]
) -> list[str]:
    """Report opposite units on the same number in already-aligned paragraphs."""
    found: list[str] = []
    for label, index, src, dst in _labeled_pairs(source, translation):
        src_units = _percent_expressions(src)
        dst_units = _percent_expressions(dst)
        for (number, unit), expressions in src_units.items():
            other_unit = "%p" if unit == "%" else "%"
            other_key = (number, other_unit)
            # Match preserved units first, regardless of their order in the paragraph.
            unmatched_src = expressions[len(dst_units.get((number, unit), [])) :]
            preserved_other = len(src_units.get(other_key, []))
            unmatched_dst = dst_units.get(other_key, [])[preserved_other:]
            for src_expr, dst_expr in zip(unmatched_src, unmatched_dst, strict=False):
                found.append(f"{label} #{index}: {src_expr} → {dst_expr}")
    return found


def _list_label(label: str) -> tuple[str, int]:
    """Split a list label into its fixed prefix and advancing component."""
    label = label.replace("(", "").replace(")", "")
    if label[-1].isalpha():
        return label[:-1], ord(label[-1].lower())
    prefix, dot, number = label.rpartition(".")
    return prefix + dot, int(number)


def _list_end(source: str, pos: int, first: str, korean: str) -> str | None:
    """Only consecutive labels can collapse into a hyphenated range."""
    if not first[0].isdecimal():
        return None
    end = None
    while item := _LIST_ITEM[korean].match(source, pos):
        try:
            prefix, value = _list_label(end or first)
            if _list_label(item[1]) != (prefix, value + 1):
                break
        except ValueError:  # Extracted digit runs can exceed Python's conversion limit.
            break
        end, pos = item[1], item.end()
    return end


def _reference_literal(number: str, korean: str, en_dash: bool) -> str:
    number = number.replace("(", "").replace(")", "")
    # A range can repeat the label and brackets, e.g. [그림 1]~[그림 3].
    after = r"[\]>\u3009]?\s*"
    before = rf"\s*(?:[\[<\u3008]?{korean}\s*)?"
    separator = rf"{after}[-~]{before}"
    literal = re.escape(number).replace(r"\-", separator)
    if korean == "표" and re.search(r"\d[A-Za-z]$", number):
        letter = f"(?i:{number[-1]})"
        literal = rf"{literal[:-1]}(?:{letter}|\({letter}\))"
    if en_dash and "-" in number:
        first = re.escape(number.partition("-")[0])
        cue = rf"{after}(?:,|·|와|과|및|부터|에서|내지){before}\d"
        literal = rf"(?:{literal}|{first}(?={cue}))"
    return literal


def find_figure_ref_mismatches(source: list[str], translation: list[str]) -> list[str]:
    """Return blocks where ``Figure N``/``Table N`` lacks ``그림 N``/``표 N``.

    Assumes the two block lists are already aligned.
    """
    found: list[str] = []
    for label, index, src, dst in _labeled_pairs(source, translation):
        source_refs = src.translate(_REFERENCE_SEPARATORS)
        translated_refs = dst.translate(_REFERENCE_SEPARATORS)
        for pattern, korean in _FIGURE_REFS:
            missing: dict[str, None] = {}
            for match in pattern.finditer(source_refs):
                plural, identifier = match.groups()
                # A range may be expanded into a list or use a different separator.
                number = identifier.partition("-")[0] if plural else identifier
                is_range = plural or _RANGE_START.match(source_refs, match.end())
                continuation = r"\.\d" if is_range else r"[.-]\d"
                original = src[match.start(2) : match.end(2)]
                literal = _reference_literal(number, korean, "\u2013" in original)
                if not is_range and (
                    end := _list_end(source_refs, match.end(), number, korean)
                ):
                    literal += rf"(?:-{_reference_literal(end, korean, False)})?"
                # Compact figure panels (Fig.2a) still compare by number only.
                suffix = r"[\dA-Za-z]" if korean == "표" else r"[\dIVXLC]"
                ref = rf"{korean}\s*{literal}(?!{suffix}|{continuation})"
                if not re.search(ref, translated_refs):
                    missing[number] = None
            found.extend(
                f"{label} #{index}: {korean} {number} 없음: {src[:60]}"
                for number in missing
            )
    return found


def load_terms(paths: list[Path]) -> list[dict[str, str]]:
    """Merge ``[{"term", "translation"}]`` files in order, skipping missing ones.

    A term repeated later (case-insensitive) is dropped, so the shared glossary
    listed first wins over a paper's term table.
    Raises ``ValueError`` naming the file when its content is malformed.
    """
    terms: dict[str, dict[str, str]] = {}
    for path in paths:
        for entry in _read_term_file(path):
            terms.setdefault(
                entry["term"].casefold(),
                {"term": entry["term"], "translation": entry["translation"]},
            )
    return list(terms.values())


def _read_term_file(path: Path) -> list[dict[str, str]]:
    """Return a term file's entries: ``[]`` if missing, ``ValueError`` if malformed."""
    if not path.is_file():
        return []
    try:
        data = json.loads(read_text(path))
    except json.JSONDecodeError as exc:
        msg = f"{path}: {exc}"
        raise ValueError(msg) from exc
    entries = check_term_entries(data, path)
    # The bot editor must still be able to repair a blank translation.
    for index, entry in enumerate(entries, 1):
        entry["term"] = entry["term"].strip()
        entry["translation"] = entry["translation"].strip()
        if not entry["term"] or not entry["translation"]:
            msg = f"{path} #{index}: 원어나 번역어가 비어 있습니다."
            raise ValueError(msg)
    return entries


def check_term_entries(data: object, path: Path) -> list[dict[str, Any]]:
    """Return ``data`` as term entries, extra keys kept.

    Raises ``ValueError`` naming ``path`` when the shape is wrong.
    """
    if not isinstance(data, list) or not all(
        isinstance(entry, dict)
        and isinstance(entry.get("term"), str)
        and isinstance(entry.get("translation"), str)
        for entry in data
    ):
        msg = f'{path}: expected [{{"term": ..., "translation": ...}}]'
        raise ValueError(msg)
    return data


class TermEntry(TypedDict):
    file: str
    index: int  # 1-based position in its file
    term: str
    translation: str


class TermShadow(TypedDict):
    kind: Literal["conflict", "duplicate"]
    kept: TermEntry
    shadowed: TermEntry


def find_term_shadows(paths: list[Path]) -> list[TermShadow]:
    """Return entries ``load_terms`` drops because an earlier one has the same term.

    ``conflict`` when the dropped translation differs from the kept one,
    ``duplicate`` when it is the same. Reads the files only; never edits them.
    """
    kept: dict[str, TermEntry] = {}
    shadows: list[TermShadow] = []
    for path in paths:
        for index, entry in enumerate(_read_term_file(path), start=1):
            current = TermEntry(
                file=str(path),
                index=index,
                term=entry["term"],
                translation=entry["translation"],
            )
            first = kept.setdefault(entry["term"].casefold(), current)
            if first is not current:
                same = first["translation"] == current["translation"]
                shadows.append(
                    TermShadow(
                        kind="duplicate" if same else "conflict",
                        kept=first,
                        shadowed=current,
                    )
                )
    return shadows


# The year can end a citation or precede a locator, range or another source.
_CITATION = re.compile(
    r"\((?P<credit>[^()]*?)\b(?:19|20)\d{2}[a-z]?\b"
    r"(?=\s*(?:[,;:)/\u2013-]|pp?\.))[^()]*\)"
)
_DATE_PREPOSITION = r"(?i:in|on|since|during|from|until|before|after|by)"
_DATED_PROSE = re.compile(
    rf"^{_DATE_PREPOSITION}\b|\b{_DATE_PREPOSITION}$"
    rf"|\s(?!cited\b)[a-z]+ed\s+{_DATE_PREPOSITION}\b"
)


def _omit_citation(match: re.Match[str]) -> str:
    credit = match["credit"].strip()
    # "surveyed in South Korea" is prose, "Council in Education" is a name.
    if credit.islower() or _DATED_PROSE.search(credit):
        return match[0]
    return " "


def find_term_violations(
    source: list[str], translation: list[str], terms: list[dict[str, str]]
) -> list[str]:
    """Return blocks whose source uses a term but whose translation lacks its
    fixed Korean rendering. Plural ``-s``/``-es`` forms count as the term;
    terms inside a parenthetical citation are skipped.

    Assumes the two block lists are already aligned.
    """
    patterns = []
    for entry in terms:
        term = entry["term"].strip()
        # A leading or trailing hyphen marks the attached side of an affix.
        left = "" if term.startswith("-") else r"(?<!\w)"
        right = "" if term.endswith("-") else r"(?:s|es)?(?!\w)"
        # All-caps acronyms (IT, US) would otherwise match common words.
        flags = 0 if term.isupper() else re.IGNORECASE
        patterns.append((re.compile(left + re.escape(term) + right, flags), entry))
    found: list[str] = []
    for label, index, src, dst in _labeled_pairs(source, translation):
        prose = _CITATION.sub(_omit_citation, src)
        found.extend(
            f"{label} #{index}: {entry['term']} → {entry['translation']} 없음: "
            f"{src[:60]}"
            for pattern, entry in patterns
            if pattern.search(prose) and entry["translation"] not in dst
        )
    return found


def interleave(source: list[str], translation: list[str]) -> list[list[str]]:
    """Group aligned blocks: ``[marker]`` for page markers, else ``[src, dst]``."""
    return [
        [src] if PAGE_MARKER.match(src) else [src, dst]
        for src, dst in zip(source, translation, strict=True)
    ]
