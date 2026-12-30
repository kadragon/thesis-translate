"""Build an editable academic HWPX from aligned source and translation blocks."""

from __future__ import annotations

import re
from bisect import bisect_left
from dataclasses import dataclass, replace
from itertools import accumulate, chain
from math import ceil
from typing import TYPE_CHECKING
from unicodedata import east_asian_width

from hwpx import HwpxDocument

from src.core.alignment import PAGE_MARKER
from src.core.paper_pdf import (
    ABSTRACT,
    TABLE_NOTE,
    Bibliography,
    PaperTable,
    aligned_table_caption,
    follows_references,
    heading_levels,
    is_reference_heading,
    table_caption,
    text_key,
    translated_table_title,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from datetime import date

    from hwpx.oxml import HwpxOxmlParagraph

    from src.core.paper_pdf import PaperPDF

_BOX_SIDE_MARGIN = 500
_BOX_VERTICAL_MARGIN = 340
_WIDE_CHARACTERS = {"F", "W"}

_ANNOTATION = re.compile(r"^\s*\(([^()]+)\)")
# Allow grammatical endings on a Korean term without splitting compounds
# such as 학습자 when the glossary only maps 학습.
_TERM_END = (
    r"(?=$|[^\w]|(?:은|는|이|가|을|를|에|에서|에게|의|와|과|도|만|로|으로|"
    r"부터|까지|보다|처럼|라고|이라는|이다|하고|하며|하는|했다|한다)(?:은|는|도|만)?(?!\w))"
)
_SOURCE_LINE = re.compile(r"^(?:출처|source)\s*:\s*", re.IGNORECASE)
_NUMBERED_MARKUP = re.compile(r"^(#{1,3})\s+")
_SECONDARY_ABSTRACT = re.compile(r"^(?:resumen|resumo)$", re.IGNORECASE)
_KEYWORDS = re.compile(
    r"^(?:keywords|palabras clave|palavras-chave|키워드|주제어)\s*:", re.IGNORECASE
)
_URL = re.compile(r"https?://[^\s<>]+", re.IGNORECASE)


def _source_term(forms: dict[str, str], source: str) -> str:
    folded = source.casefold()
    for form, term in forms.items():
        # Keep US/us and ITs/its distinct, but allow names such as Covid-19.
        sensitive = term.isupper() and not any(char.isdigit() for char in term)
        word = form if sensitive else form.casefold()
        if re.search(
            rf"(?<!\w){re.escape(word)}(?!\w)", source if sensitive else folded
        ):
            return term
    return ""


def _includes_gloss(annotation: str, form: str, term: str) -> bool:
    """Keep expanded glosses and acronyms, including their extra information."""
    if re.search(rf"(?<!\w){re.escape(form.casefold())}(?!\w)", annotation.casefold()):
        return True
    words = term.replace("-", " ").split()
    initials = {
        "".join(word[0] for word in term.split()).upper(),
        "".join(word[0] for word in words).upper(),
        "".join(word[0] for word in words if word.casefold() != "of").upper(),
    }
    return any(
        len(abbr) > 1 and re.search(rf"(?<!\w){re.escape(abbr)}s?(?!\w)", annotation)
        for abbr in initials
    )


class _TermNotes:
    def __init__(self, terms: list[dict[str, str]]) -> None:
        self.forms: dict[str, dict[str, str]] = {}
        for entry in terms:
            original, korean = entry["term"], entry["translation"]
            if korean.casefold() != original.casefold() and korean.strip():
                self.forms.setdefault(korean, {})[original] = original

        # Map regular plurals to the same first-use key, after all exact entries.
        registered = {entry["term"].casefold() for entry in terms}
        for forms in self.forms.values():
            for term in list(forms):
                if not re.search(r"[a-zA-Z]$", term):
                    continue
                takes_es = term.casefold().endswith(("s", "x", "z", "ch", "sh"))
                plural = term + ("es" if takes_es else "s")
                if plural.casefold() not in registered:
                    forms[plural] = term

        self.used: set[str] = set()
        keys = sorted(self.forms, key=len, reverse=True)
        self.pattern = (
            re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, keys)) + ")" + _TERM_END)
            if keys
            else None
        )

    def runs(self, source: str, translation: str) -> Iterator[tuple[str, bool]]:
        if not self.pattern:
            yield translation, False
            return
        cursor = 0
        for match in self.pattern.finditer(translation):
            if match.start() < cursor:
                continue
            existing = _ANNOTATION.match(translation[match.end() :])
            forms = self.forms[match[0]]
            annotation = existing[1].strip() if existing else ""
            end = match.end()
            for form, original in forms.items():
                if existing and form.casefold() == annotation.casefold():
                    end += existing.end()
                    if form == original:
                        annotation = original
                    break
            else:
                original = _source_term(forms, source)
                if not original:
                    continue
                if existing and any(
                    _includes_gloss(annotation, candidate, original)
                    for candidate, term in forms.items()
                    if term == original
                ):
                    self.used.add(original.casefold())
                    continue
                annotation = original
            yield translation[cursor : match.end()], False
            if original.casefold() not in self.used:
                self.used.add(original.casefold())
                yield f"({annotation})", True
            cursor = end
        if cursor < len(translation):
            yield translation[cursor:], False


@dataclass(frozen=True)
class _Style:
    name: str
    size: int
    align: str = "LEFT"
    bold: bool = False
    color: str = "#000000"
    spacing: int = 150
    indent: int = 0
    left: int = 0
    before: int = 0
    after: int = 0
    keep: bool = False


_STYLE_SPECS = {
    "title": _Style("논문 제목", 15, "CENTER", bold=True, after=800, keep=True),
    "body": _Style("논문 본문", 12, "JUSTIFY", spacing=160, indent=1200, after=400),
    "front": _Style("논문 초록·키워드", 12, "JUSTIFY", spacing=160, after=400),
    "abstract": _Style("초록 제목", 12, bold=True, before=800, after=400, keep=True),
    "page": _Style(
        "원문 쪽 번호", 9, color="#666666", before=300, after=300, keep=True
    ),
    "meta": _Style("서지 정보", 9, after=80),
    "table": _Style("표 내용", 9, "CENTER", spacing=140),
    "table_header": _Style("표 머리행", 9, "CENTER", bold=True, spacing=140),
    "caption": _Style("표 제목", 11, "CENTER", bold=True, before=500, keep=True),
    "note": _Style("표 주", 9, color="#444444", after=500),
    "reference": _Style("참고문헌 항목", 10, indent=-1000, left=1000, after=250),
    "source": _Style("출처", 10, before=600, after=250),
}


@dataclass(frozen=True)
class _StyleIds:
    style: str
    paragraph: str
    char: str


def _styles(document: HwpxDocument) -> dict[str, _StyleIds]:
    specs = dict(_STYLE_SPECS)
    outlines = document.styles.ensure_outline_styles()
    numbering = document.sections[0].properties.outline_shape_id_ref
    for level, outline in enumerate(outlines[:3], 1):
        specs[f"h{level}"] = _Style(
            outline.name or f"개요 {level}",
            14 if level == 1 else 12,
            bold=True,
            before=1000 if level == 1 else 700,
            after=400,
            keep=True,
        )
        if numbering is not None:
            document.styles.set_numbering_level(numbering, level, text="")
    styles = {}
    for key, spec in specs.items():
        outline_style = document.styles.get(spec.name)
        paragraph = document.styles.ensure_paragraph_format(
            base_para_pr_id_ref=outline_style.para_pr_id_ref if outline_style else None,
            alignment=spec.align,
            margins={
                "intent": spec.indent,
                "left": spec.left,
                "right": 0,
                "prev": spec.before,
                "next": spec.after,
            },
            line_spacing=spec.spacing,
            break_setting={
                "keep_with_next": spec.keep,
                "widow_orphan": True,
                "break_non_latin_word": "BREAK_WORD",
            },
        )
        char = document.styles.ensure_run(
            font="맑은 고딕",
            size=spec.size,
            bold=spec.bold,
            color=spec.color,
        )
        style = document.styles.ensure_style(
            spec.name,
            para_pr_id_ref=paragraph,
            char_pr_id_ref=char,
        )
        styles[key] = _StyleIds(style, paragraph, char)
    return styles


def _term_style(document: HwpxDocument, char_id: str) -> str:
    return document.styles.ensure_run(
        base_char_pr_id_ref=char_id, size=8, color="#555555"
    )


class _Document:
    def __init__(
        self,
        title: str,
        bibliography: Bibliography,
        translated_on: date,
        title_runs: Iterator[tuple[str, bool]],
    ) -> None:
        self.document = HwpxDocument.new()
        self.document.page.setup(
            paper_size="A4",
            margin_left_mm=20,
            margin_right_mm=20,
            margin_top_mm=15,
            margin_bottom_mm=10,
            header_margin_mm=5,
            footer_margin_mm=5,
        )
        self.styles = _styles(self.document)
        width = self.document.paragraphs[0].available_width
        assert width is not None  # The A4 page setup supplies a body width.
        self.width = width
        self.border = self.document.styles.ensure_border_fill(
            border_color="#444444",
            border_width_mm=0.12,
        )
        self.shaded = self.document.styles.ensure_border_fill(
            border_color="#444444",
            border_width_mm=0.12,
            fill_color="#EEEEEE",
        )
        first = self.document.paragraphs[0]
        self._apply(first, "title")
        self._runs(first, "title", title_runs)
        self.document.parts.set_document_metadata(
            title=title, creator=bibliography.authors or None
        )
        self._bibliography(bibliography, translated_on)
        self.document.page.set_page_number(control=False)

    def _apply(self, paragraph: HwpxOxmlParagraph, role: str) -> None:
        style = self.styles[role]
        paragraph.style_id_ref = style.style
        paragraph.para_pr_id_ref = style.paragraph

    def _bibliography(self, info: Bibliography, translated_on: date) -> None:
        values = (
            ("원제", info.title),
            ("저자", info.authors),
            ("소속", info.affiliation),
            ("수록 도서·학술지", info.publication),
            ("원문 쪽", info.pages),
            ("DOI", info.doi),
            ("라이선스", info.license),
            ("출처 URL", info.url),
            ("번역일", translated_on.isoformat()),
            ("번역·검토", "AI 번역 후 검토"),
        )
        # Reserve the full wrapped bibliography height so the text below the
        # floating box paginates within the body area.
        spec = _STYLE_SPECS["meta"]
        width = self.width - 2 * _BOX_SIDE_MARGIN
        line_height = spec.size * spec.spacing + spec.after
        height = 2 * _BOX_VERTICAL_MARGIN
        for label, value in values:
            text = f"{label}  {value or '—'}"
            units = sum(
                100 if east_asian_width(ch) in _WIDE_CHARACTERS else 64 for ch in text
            )
            height += ceil(units * spec.size / width) * line_height
        table = self.document.add_table(
            1,
            1,
            width=self.width,
            height=height,
            border_fill_id_ref=self.border,
            treat_as_char=False,
        )
        table.set_cell_border_fill(0, 0, self.shaded)
        table.set_in_margins(
            left=_BOX_SIDE_MARGIN,
            right=_BOX_SIDE_MARGIN,
            top=_BOX_VERTICAL_MARGIN,
            bottom=_BOX_VERTICAL_MARGIN,
        )
        cell = table.cell(0, 0)
        style = self.styles["meta"]
        label_char = self.document.styles.ensure_run(
            base_char_pr_id_ref=style.char, bold=True
        )
        for index, (label, value) in enumerate(values):
            p = cell.paragraphs[0] if index == 0 else cell.add_paragraph()
            self._apply(p, "meta")
            p.add_run(f"{label}  ", char_pr_id_ref=label_char)
            p.add_run(value or "—", char_pr_id_ref=style.char)

    def paragraph(
        self, text: str, role: str, runs: Iterator[tuple[str, bool]] | None = None
    ) -> None:
        style = self.styles[role]
        p = self.document.add_paragraph(
            style=style.style,
            para_pr_id_ref=style.paragraph,
            include_run=False,
        )
        self._runs(p, role, runs if runs is not None else iter([(text, False)]))

    def _runs(
        self, p: HwpxOxmlParagraph, role: str, runs: Iterator[tuple[str, bool]]
    ) -> None:
        char = self.styles[role].char
        for text, annotated in runs:
            if text:
                p.add_run(
                    text,
                    char_pr_id_ref=_term_style(self.document, char)
                    if annotated
                    else char,
                )

    def _rule(
        self,
        rows: tuple[int, int, int] | None,
        cols: tuple[int, int, int] | None,
        header: bool,
    ) -> str:
        """Academic rules: open sides, heavy top and bottom, double header rule."""
        thin: dict[str, object] = {"type": "SOLID", "width_mm": 0.12}
        heavy: dict[str, object] = {"type": "SOLID", "width_mm": 0.4}
        double: dict[str, object] = {"type": "DOUBLE_SLIM", "width_mm": 0.5}
        if rows is None or cols is None:
            sides = {"left": None, "right": None, "top": heavy, "bottom": heavy}
        else:
            first_row, end_row, last_row = rows
            first_col, end_col, last_col = cols
            sides = {
                "left": None if first_col == 0 else thin,
                "right": None if end_col == last_col else thin,
                "top": heavy if first_row == 0 else double if first_row == 1 else thin,
                "bottom": double if header else heavy if end_row == last_row else thin,
            }
        return self.document.styles.ensure_border_fill(
            border_color="#000000",
            sides=sides,
            fill_color="#D9D9D9" if header else None,
        )

    def table(
        self,
        table: PaperTable,
        original: PaperTable,
        terms: _TermNotes,
        source_title: str,
        notes: list[tuple[str, str]] | None = None,
    ) -> None:
        label = f"표 {table.number}" + (". " if table.caption else "")
        title = terms.runs(source_title, table.caption)
        self.paragraph(label + table.caption, "caption", chain([(label, False)], title))
        native = self.document.add_table(
            len(table.rows),
            len(table.rows[0]),
            width=self.width,
            border_fill_id_ref=self._rule(None, None, False),
            treat_as_char=False,
            page_split="CELL",
            header_rows=1,
        )
        if original.widths:
            native.set_column_widths(original.widths)
        native.set_in_margins(left=510, right=510, top=141, bottom=141)
        ends = {}
        for first_row, first_col, last_row, last_col in original.spans:
            native.merge_cells(first_row, first_col, last_row, last_col)
            ends[first_row, first_col] = (last_row, last_col)
        last_row_index, last_col_index = len(table.rows) - 1, len(table.rows[0]) - 1
        for row_index, (row, originals) in enumerate(
            zip(table.rows, original.rows, strict=True)
        ):
            role = "table" if row_index else "table_header"
            for col_index, (cell_text, source_text) in enumerate(
                zip(row, originals, strict=True)
            ):
                if cell_text is None:
                    continue
                cell = native.cell(row_index, col_index)
                end_row, end_col = ends.get(
                    (row_index, col_index), (row_index, col_index)
                )
                cell.border_fill_id_ref = self._rule(
                    (row_index, end_row, last_row_index),
                    (col_index, end_col, last_col_index),
                    header=row_index == 0,
                )
                p = cell.paragraphs[0]
                self._apply(p, role)
                self._runs(p, role, terms.runs(source_text or "", cell_text))
        if notes:
            runs = chain.from_iterable(
                terms.runs(source, text) for source, text in notes
            )
            self.paragraph("".join(text for _, text in notes), "note", runs)
        elif table.note:
            self.paragraph(
                f"주. {table.note}",
                "note",
                terms.runs(original.note, f"주. {table.note}"),
            )


def _front_info(
    info: Bibliography, source: list[str], citations: list[str]
) -> tuple[Bibliography, int | None]:
    key = text_key(info.title)
    title_index = next(
        (i for i, text in enumerate(source) if key and text_key(text) == key), None
    )
    if title_index is None:
        title_index = next(
            (i for i, text in enumerate(source) if not PAGE_MARKER.fullmatch(text)),
            None,
        )
    markers = [text[2:] for text in source if PAGE_MARKER.fullmatch(text)]
    page_range = (
        (f"{markers[0]}\u2013{markers[-1]}" if len(markers) > 1 else markers[0])
        if markers
        else ""
    )
    url = _URL.search(" ".join(reversed(citations)))
    info = replace(
        info,
        title=info.title or (source[title_index] if title_index is not None else ""),
        pages=info.pages or page_range,
        url=url[0].rstrip(".,;)") if url else info.url,
    )
    return info, title_index


def prepare_translated_tables(
    raw: object, paper: PaperPDF, blocks: list[tuple[str, str]]
) -> tuple[dict[str, PaperTable], list[str]]:
    """Check translated table JSON against the PDF grids and source captions.

    Return the tables for `build_hwpx` and the sorted numbers of PDF tables
    that will keep their original cells.
    """
    if not isinstance(raw, dict):
        msg = "표 파일은 표 번호를 키로 하는 JSON 객체여야 합니다."
        raise TypeError(msg)
    tables = {
        number: _translated_table(number, values, paper.tables.get(number))
        for number, values in raw.items()
    }
    captions = {
        match[1]
        for source, text in blocks
        if (match := aligned_table_caption(source, text, paper))
    }
    extras = tables.keys() - paper.tables.keys() - captions
    if extras:
        msg = f"원문에서 표 번호를 확인할 수 없습니다. {', '.join(sorted(extras))}"
        raise ValueError(msg)
    return tables, sorted(paper.tables.keys() - tables.keys())


def _translated_table(
    number: str, values: object, grid: PaperTable | None
) -> PaperTable:
    if not isinstance(values, dict):
        msg = f"표 {number} 항목은 JSON 객체여야 합니다."
        raise TypeError(msg)
    rows = values.get("rows")
    caption, note = values.get("caption", ""), values.get("note", "")
    if (
        not isinstance(rows, list)
        or not rows
        or not isinstance(rows[0], list)
        or not rows[0]
        or any(
            not isinstance(row, list)
            or len(row) != len(rows[0])
            or any(cell is not None and not isinstance(cell, str) for cell in row)
            for row in rows
        )
        or not isinstance(caption, str)
        or not isinstance(note, str)
    ):
        msg = (
            f"표 {number}의 rows는 직사각형 배열이어야 합니다. "
            "표 제목과 주에는 문자열을 입력하세요."
        )
        raise ValueError(msg)
    if grid:
        _verify_table_cells(grid, rows)
    elif any(cell is None for row in rows for cell in row):
        msg = (
            f"표 {number}의 셀 경계를 PDF에서 확인할 수 없습니다. "
            "빈 셀에는 빈 문자열을 쓰세요."
        )
        raise ValueError(msg)
    return PaperTable(number, caption, rows, note)


def _verify_table_cells(grid: PaperTable, rows: list[list[str | None]]) -> None:
    shape = [[cell is None for cell in row] for row in grid.rows]
    if [[cell is None for cell in row] for row in rows] != shape:
        msg = f"표 {grid.number}의 행·열 수와 병합된 셀 위치가 원본 PDF와 다릅니다."
        raise ValueError(msg)
    for original, translated in zip(grid.rows, rows, strict=True):
        if any(
            old and not (new and new.strip())
            for old, new in zip(original, translated, strict=True)
        ):
            msg = f"표 {grid.number}에 원문이 있는 셀이 비어 있습니다."
            raise ValueError(msg)


def _table_with_translation(
    original: PaperTable, extra: PaperTable, caption: str
) -> PaperTable:
    return replace(
        original,
        rows=extra.rows,
        caption=caption or extra.caption or original.caption,
        note=extra.note or original.note,
    )


def _table_notes(
    blocks: list[tuple[str, str, str]], captions: dict[int, re.Match[str]]
) -> tuple[dict[str, list[tuple[str, str]]], set[int]]:
    """Keep each translated note paired with its source across table parts."""
    notes: dict[str, list[tuple[str, str]]] = {}
    consumed: set[int] = set()
    for index, caption in captions.items():
        number = caption[1]
        for position in range(index + 1, len(blocks)):
            source, text, _ = blocks[position]
            if not TABLE_NOTE.fullmatch(source):
                break
            notes.setdefault(number, []).append((source, text))
            consumed.add(position)
    return {number: _join_notes(parts) for number, parts in notes.items()}, consumed


def _join_notes(parts: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Share a note prefix until the attribution changes."""
    result: list[tuple[str, str]] = []
    seen = set()
    was_source = False
    for source, text in parts:
        translated = TABLE_NOTE.fullmatch(text)
        body = translated[1] if translated else text
        if not body.strip():
            continue
        attribution = bool(
            translated
            and text.casefold().startswith(("출처", "source", "fuente", "fonte"))
        )
        key = (attribution, body)
        if key in seen:
            continue
        seen.add(key)
        if attribution and len(parts) > 1:
            part = text
        elif not result or was_source:
            part = f"주. {body}"
        else:
            part = body
        result.append((source, (" " if result else "") + part))
        was_source = attribution
    return result


def _table_at(
    number: str,
    text: str,
    paper: PaperPDF,
    translations: dict[str, PaperTable],
) -> tuple[PaperTable, PaperTable]:
    extra = translations.get(number)
    original = paper.tables.get(number) or extra
    if original is None:
        msg = f"표 {number}의 셀 경계를 읽지 못했습니다. --tables로 셀을 지정하세요."
        raise ValueError(msg)
    title = translated_table_title(text, number)
    return _table_with_translation(original, extra or original, title), original


def _citation_start(blocks: list[tuple[str, str]], paper: PaperPDF) -> int:
    """Only the closing source blocks describe the paper itself."""
    start = len(blocks)
    while start and _SOURCE_LINE.match(blocks[start - 1][1]):
        start -= 1
    if 0 < start < len(blocks) and TABLE_NOTE.fullmatch(blocks[start][0]):
        before = blocks[start - 1]
        if aligned_table_caption(*before, paper) or TABLE_NOTE.fullmatch(before[0]):
            return start + 1
    return start


def _reference_start(blocks: list[tuple[str, str]]) -> int | None:
    return next(
        (i for i in reversed(range(len(blocks))) if is_reference_heading(blocks[i][0])),
        None,
    )


def _reference_blocks(
    heading: str, references: list[str]
) -> Iterator[tuple[str, str, str]]:
    yield heading, "참고문헌", "h1"
    for entry in references:
        yield entry, entry, "reference"


_SOURCES_HEADING = re.compile(
    r"(?:(?:primary|secondary|key|other)\s+)?sources[.:]?", re.IGNORECASE
)
# An abbreviated group author ends with its own period: "Name (ABC). (2020)."
_AUTHOR_YEAR = re.compile(
    r"^([^\W\d_][\w.,'\u2019& -]{0,149}(?:\s+[(\[][A-Z][\w.& -]{1,29}[)\]]\.)?)"
    r"\s+\((?:\d{4}[a-z]?|n\.d\.)\)\."
)
# Lowercase words found inside personal and group names. Any other one, such as a verb,
# makes the text before the year a sentence.
_NAME_WORD = re.compile(
    r"a|al|and|at|by|et|for|in|of|on|the|to|with"
    r"|af|da|das|de|del|della|den|der|des|di|do|dos|du|e|el|i|la|las|le|les|los"
    r"|ten|ter|und|van|von|y|zu|zum|zur"
)
# A group author's own period: not that of "et al.", an initial or "Jr.".
_CLOSED_AUTHOR = re.compile(r"(?:\w{3}|[)\]])\.$")
_NUMBERED_ENTRY = re.compile(
    r"^(?:\[\d+\]|\d+\.)\s+(?:\S+,\s+[A-Z]\.|\S+\s+[A-Z]{1,3}[,.].*\b\d{4};\s*\d+[:(])"
)
# Initials, up to two short particles such as "van der", and a one- or two-word surname.
_INITIALS_AUTHOR = (
    r"(?:[^\W\d_a-z]\.[\s-]?)+(?:[a-z]{1,3}\s+){0,2}"
    r"[^\W\d_a-z][\w'\u2019-]+(?:\s+[^\W\d_a-z][\w'\u2019-]+)?"
)
# Punctuation right after the names separates an entry from a sentence about a person.
# The period of "et al." does not when a lowercase word follows, even after "(2020)".
_BRACKETED_ENTRY = re.compile(
    rf"^\[\d+\]\s+{_INITIALS_AUTHOR}(?:\s+(?:and|&)\s+{_INITIALS_AUTHOR})?"
    r"(?:[.,]|\s+et\s+al(?:,|\.(?!\s+(?:[(\[][^)\]]*[)\]]\s+)?[a-z]+\b)))"
)


def _author_year_entry(source: str) -> bool:
    match = _AUTHOR_YEAR.match(source)
    if not match:
        return False
    author = match[1]
    return bool(_CLOSED_AUTHOR.search(author)) or not any(
        word.isalpha() and word.islower() and not _NAME_WORD.fullmatch(word)
        for word in author.split()
    )


def _fallback_entry(source: str, heading: str) -> bool:
    # Only the current heading can authorize replacing a translation.
    if not is_reference_heading(heading) and not _SOURCES_HEADING.fullmatch(
        _NUMBERED_MARKUP.sub("", heading)
    ):
        return False
    return _author_year_entry(source) or any(
        pattern.match(source) for pattern in (_NUMBERED_ENTRY, _BRACKETED_ENTRY)
    )


def _pdf_entry_end(
    blocks: list[tuple[str, str]], start: int, entries: list[str]
) -> int:
    """Return the exclusive end of a complete PDF entry, or start on a partial match."""
    key = ""
    for index in range(start, len(blocks)):
        source = blocks[index][0]
        if PAGE_MARKER.fullmatch(source):
            continue
        if _NUMBERED_MARKUP.match(source) or follows_references(source):
            break
        part = text_key(source)
        if not part:
            break
        key += part
        # The first sorted entry at or after the key must share its prefix.
        pos = bisect_left(entries, key)
        if pos == len(entries) or not entries[pos].startswith(key):
            break
        if entries[pos] == key:
            return index + 1
    return start


def _without_plain_captions(
    references: list[str], blocks: list[tuple[str, str]], paper: PaperPDF
) -> list[str]:
    """Cut "Table 1 Title" and the text after it from the entry it was read into.

    The PDF reader cannot tell this caption from prose, so it does not end the list.
    """
    captions = [
        text_key(source)
        for source, text in blocks
        if not table_caption(source) and aligned_table_caption(source, text, paper)
    ]
    kept = []
    for entry in references:
        words = entry.split()
        keys = [text_key(word) for word in words]
        starts = list(accumulate(map(len, keys), initial=0))
        joined = "".join(keys)
        # "Table 1: Title" is the entry's own title; the caption has no separator.
        cuts = (
            index
            for index, at in enumerate(starts)
            if any(
                joined.startswith(caption, at) and at + len(caption) in starts
                for caption in captions
            )
            and not table_caption(re.sub(r"^\W+", "", " ".join(words[index:])))
        )
        if text := " ".join(words[: next(cuts, None)]):
            kept.append(text)
    return kept


def _place_references(
    blocks: list[tuple[str, str]], paper: PaperPDF
) -> Iterator[tuple[str, str, str]]:
    references = _without_plain_captions(paper.references, blocks, paper)
    start = _reference_start(blocks)
    entries = sorted(map(text_key, references)) if start is not None else []
    matched_until = 0
    heading = ""
    for index, (source, text) in enumerate(blocks):
        if index == start:
            heading = source
            yield from _reference_blocks("References", references)
            continue
        if follows_references(source) or aligned_table_caption(source, text, paper):
            heading = ""
        if heading and _NUMBERED_MARKUP.match(source):
            heading = source
        elif heading and not PAGE_MARKER.fullmatch(source):
            if entries:
                if is_reference_heading(heading):
                    continue
                if index >= matched_until:
                    matched_until = _pdf_entry_end(blocks, index, entries)
                if index < matched_until:
                    continue
            elif _fallback_entry(source, heading):
                yield source, source, "reference"
                continue
        yield source, text, ""
    if start is None and references:
        # An appended bibliography has no source page of its own.
        yield from _reference_blocks("", references)


def _main_blocks(
    blocks: list[tuple[str, str]], paper: PaperPDF
) -> Iterator[tuple[str, str, str]]:
    primary_seen = False
    abstract = ""
    placed = list(_place_references(blocks, paper))
    levels = heading_levels(
        [
            "" if role or aligned_table_caption(source, text, paper) else source
            for source, text, role in placed
        ],
        paper.bibliography.chapter,
        paper.headings,
        tagged=paper.tagged_headings,
    )
    for (source, text, role), level in zip(placed, levels, strict=True):
        if role:
            yield source, text, role
            continue
        if PAGE_MARKER.fullmatch(source):
            yield source, f"[{source}]", "page"
            continue
        if ABSTRACT.fullmatch(source):
            abstract = (
                "secondary"
                if primary_seen and _SECONDARY_ABSTRACT.fullmatch(source)
                else "primary"
            )
            primary_seen = True
            if abstract == "primary":
                yield source, text, "abstract"
            continue
        if _KEYWORDS.match(source) and abstract:
            if abstract == "primary":
                yield source, text, "front"
            abstract = ""
            continue
        if level:
            abstract = ""
            yield source, _NUMBERED_MARKUP.sub("", text), f"h{level}"
        elif abstract != "secondary":
            yield source, text, "front" if abstract else "body"


def _body(
    export: _Document,
    paper: PaperPDF,
    blocks: list[tuple[str, str, str]],
    translations: dict[str, PaperTable],
    terms: _TermNotes,
) -> None:
    emitted: set[str] = set()
    captions = {
        i: match
        for i, (source, text, role) in enumerate(blocks)
        if role in {"body", "front"}
        and (match := aligned_table_caption(source, text, paper))
    }
    # A prose reference alone cannot anchor a manually supplied grid.
    manual = translations.keys() - paper.tables.keys()
    if missing := manual - {caption[1] for caption in captions.values()}:
        msg = f"표 제목을 확인할 수 없습니다. {', '.join(sorted(missing))}"
        raise ValueError(msg)
    notes, consumed = _table_notes(blocks, captions)
    pending_page = ""
    for i, (source, text, role) in enumerate(blocks):
        if i in consumed:
            continue
        if role == "page":
            pending_page = text
            continue
        caption = captions.get(i)
        if caption and caption[1] in emitted:
            continue
        # A merged table can leave only its repeated caption on the next page.
        if pending_page and source:
            export.paragraph(pending_page, "page")
        pending_page = ""
        if caption:
            number = caption[1]
            table, original = _table_at(number, text, paper, translations)
            export.table(
                table,
                original,
                terms,
                caption[2] or original.caption,
                notes.get(number),
            )
            emitted.add(table.number)
        elif role == "reference":
            export.paragraph(text, role)
        else:
            export.paragraph(text, role, terms.runs(source, text))

    for number, original in paper.tables.items():
        if number not in emitted:
            table = _table_with_translation(
                original, translations.get(number, original), ""
            )
            export.table(table, original, terms, original.caption)


def build_hwpx(
    paper: PaperPDF,
    blocks: list[tuple[str, str]],
    terms: list[dict[str, str]],
    tables: dict[str, PaperTable],
    translated_on: date,
) -> bytes:
    """Apply the academic template without rewriting the aligned input files."""
    citation_start = _citation_start(blocks, paper)
    citations = [text for _, text in blocks[citation_start:]]
    blocks = blocks[:citation_start]
    info, title_index = _front_info(
        paper.bibliography, [source for source, _ in blocks], citations
    )
    source_title, title = (
        blocks[title_index] if title_index is not None else (info.title, info.title)
    )
    annotations = _TermNotes(terms)
    export = _Document(
        title, info, translated_on, annotations.runs(source_title, title)
    )
    if title_index is not None:
        blocks = blocks[:title_index] + blocks[title_index + 1 :]
    visible = list(_main_blocks(blocks, paper))
    _body(export, paper, visible, tables, annotations)
    for citation in citations:
        export.paragraph(citation, "source")
    if info.url and all(info.url not in citation for citation in citations):
        export.paragraph(f"출처 URL  {info.url}", "source")
    return export.document.to_bytes()
