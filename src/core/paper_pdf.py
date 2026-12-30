"""Read academic metadata, headings, references and table grids from a text PDF."""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from itertools import pairwise, takewhile
from typing import TYPE_CHECKING, Any, NamedTuple

import pdfplumber
from pdfminer.pdfexceptions import PDFException, PSException
from pdfminer.pdfinterp import PDFPageInterpreter
from pdfminer.pdftypes import PDFObjRef, resolve1
from pdfminer.psparser import literal_name
from pdfplumber.page import PDFPageAggregatorWithMarkedContent
from pdfplumber.utils import extract_text, objects_to_bbox
from pdfplumber.utils.exceptions import MalformedPDFException, PdfminerException

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Iterator
    from pathlib import Path

    from pdfminer.psparser import PSLiteral
    from pdfplumber.page import Page
    from pdfplumber.table import Table

Box = tuple[float, float, float, float]  # x0, top, x1, bottom in PDF points

_MAX_CAPTION_GAP = 50
_MAX_HEADING_LENGTH = 150
_MIN_TITLE_WORDS = 2
_CONTINUATION_PAGE_FRACTION = 0.20
_PAGE_BREAK_SLACK = 50  # tables cut by one page break end about this close together
_NOTE_LINE_ALIGNMENT = 8
_NOTE_GAP_FRACTION = 0.6
_GUTTER_BAND = (0.35, 0.65)  # page-width fractions where a second column can start
_GUTTER_SLACK = 10  # text and grids of one column start about this close together
_MIN_COLUMN_LINES = 3
_MIN_WIDE_LINES = 2  # of the lines of a column with short ones
_MIN_LINE_FRACTION = 0.15  # of the page width; parts of table notes are narrower
_GRID_WEIGHT = 2  # lines of text that a grid across the page middle counts for
_MAX_GRID_INDENT = 30
_MAX_PAGE_PARTS = 2  # one part of a table in each column
_LINE_SLACK = 2  # lines side by side start about this close together
_SECTION_GAP = 40  # beside a heading across both columns, from line to line
_WORD_GAP = 0.13  # of the text size; some PDFs have no space characters

# A compact en dash joins number components. A spaced dash introduces the title.
_NUMBER_PART = r"[.\u2013-]\d+"
# In "Table 1\u20132019 survey results", the year starts the title.
_TABLE_NUMBER_PART = rf"(?!\u2013[12]\d{{3}}(?:년|\s+\S)){_NUMBER_PART}"
# Keep the whole number: "Table 1.2 shows ..." cannot backtrack to "Table 1.".
_TABLE_PREFIX = r"^(?:table|tabla|tabela|표)\s+"
TABLE_CAPTION = re.compile(
    rf"{_TABLE_PREFIX}(\d+(?:{_TABLE_NUMBER_PART})*+|(?-i:[IVXLC]+))"
    r"(?:\s*\((?:continued|cont\.|continuaci[oó]n|계속)\))?"
    r"\s*(?:[.:\u2013\u2014-]\s*(.*)|$)",
    re.IGNORECASE,
)
_SPACED_CAPTION = re.compile(
    rf"{_TABLE_PREFIX}(\d+(?:{_NUMBER_PART})+)\s+(.+)$", re.IGNORECASE
)
# Prose looks the same ("Table 1 shows ..."), so only a translation can confirm it.
_PLAIN_CAPTION = re.compile(rf"{_TABLE_PREFIX}(\d+)\s+(.+)$", re.IGNORECASE)
_CITATION_MARKS = (
    r"(?:\s*(?:\[[^\[\]]*\]|\([^()]*\))"
    r"|[\d\u00b9\u00b2\u00b3\u2070\u2074-\u2079,\u2013-]|(?<=,)\s+(?=\d))*"
)
# With a citation mark, a sentence needs its period: "표 1 캐나다 [12]" is a title.
# So is "캐나다 (2020).": a citation in a sentence names its author.
_YEARS_ONLY = r"\s*\([12]\d{3}(?:[\u2013-]\d{2,4})?년?\)\.$"
_KOREAN_SENTENCE = re.compile(
    rf"다(?!{_YEARS_ONLY})(?:[.)]*|\)*{_CITATION_MARKS}\.[.)]*{_CITATION_MARKS})$"
)
# A mark after the caption, or in place of it: "Table 1. Results (continued)". The
# words also end plain titles, so a mark needs brackets or a separator before it,
# and a noun ("treatment continuation") needs brackets.
_CONTINUED = r"(?:cont(?:['\u2019]?d|inued)?|concluded|계속)\b"
_CONTINUATION = r"(?:continuation|continuaci[oó]n|continuação)\b"
_CONTINUED_FROM = r"(?:\W+(?:from|on)\b.*\bp(?:age|p)?\b.*)?\W*$"
_CONTINUED_MARK = re.compile(
    rf"(?:(?:^|[(\[])\s*(?:{_CONTINUED}|{_CONTINUATION})"
    rf"|(?:[,;:.\u2013\u2014]|\s-)\s*{_CONTINUED}){_CONTINUED_FROM}",
    re.IGNORECASE,
)
_CONTINUED_WORD = re.compile(rf"\b{_CONTINUED}{_CONTINUED_FROM}", re.IGNORECASE)
_TABLE_LABEL = re.compile(
    r"\b(?:table|tabla|tabela|표)\s+(?:\d|(?-i:[IVXLC]))", re.IGNORECASE
)
TABLE_NOTE = re.compile(
    r"^(?:note|nota|source|fuente|fonte|주|출처)\s*[.:]\s*(.*)", re.IGNORECASE
)
REFERENCES = re.compile(
    r"^(?:references|bibliography|referencias|bibliograf[ií]a|referências|참고\s*문헌)\s*[:.]?$",
    re.IGNORECASE,
)
# A table cell that starts with a number, such as "12", "-.45**" or "< .001".
_VALUE = re.compile(r"[<>=\u2264\u2265+\u2212\u2013(-]*\s*[.,]?\d")
ABSTRACT = re.compile(r"^(?:abstract|resumen|resumo|초록|요약)\s*[:.]?$", re.IGNORECASE)
_MAIN_HEADING = re.compile(
    r"^(?:introduction|introducci[oó]n|conclusions?|conclusi[oó]n(?:es)?|"
    r"methods?|results?|discussion|서론|결론|고찰|연구\s*방법|연구\s*결과)[.:]?$",
    re.IGNORECASE,
)
_BACK_MATTER = re.compile(
    r"^(?:appendix|appendices|ap[eé]ndice|anexo|부록)"
    r"(?:\s+(?-i:[A-Z0-9]{1,4}))?(?:[.:](?:\s+.{1,100})?)?$"
    r"|^(?:about the authors?|author biographies|author note|"
    r"supplement(?:ary material)?|supporting\s*information|"
    r"acknowledg(?:e)?ments?|data availability(?: statement)?|conflicts? of interest|"
    r"declaration of competing interest|funding)[:.]?$"
    r"|^(?:(?-i:A)uthor contributions|(?-i:L)icense and terms|STAR[+ ]methods):?$",
    re.IGNORECASE,
)
_FIGURE_LABEL = r"(?:fig\.\s*|(?:fig|figure\.?|figura|그림)\s+)"
_FIGURE_NUMBER = rf"(?:\d+(?:{_NUMBER_PART})*+|(?-i:[IVXLC]+))"
# Require punctuation after the full number to end a wrapped reference.
FIGURE_CAPTION = re.compile(rf"^{_FIGURE_LABEL}{_FIGURE_NUMBER}\s*[.:]", re.IGNORECASE)
# At a page edge, protect spaced titles even without punctuation after the number.
SPACED_FIGURE = re.compile(
    rf"^{_FIGURE_LABEL}\d+(?:{_NUMBER_PART})+\s+\S", re.IGNORECASE
)
_JOINT_REFERENCE = re.compile(
    r"^(?:and|or|&|및|또는)\s+"
    rf"(?:{_FIGURE_LABEL}|figs\.\s*|(?:figs|figures\.?|tables?|표)\s+)"
    rf"{_FIGURE_NUMBER}",
    re.IGNORECASE,
)
# The text of the note can stand in the line of its heading.
_PUBLISHER_NOTE = re.compile(
    r"^Publisher['\u2019]s [Nn]ote(?:[.:]?$|[.:]?\s+Springer Nature remains neutral)"
)
_HEADING_MARKUP = re.compile(r"^#{1,3}\s+")
_HEADING_TAGS = {"H1": 1, "H2": 2, "H3": 3}
_BLOCK_TAGS = {"P", "LI", *_HEADING_TAGS}
_TAG_NAMES = {"ListItem": "LI"}  # some publishers give no role map for these
_PAGE_MARKER = re.compile(r"^p\.\d+$")
_NUMBERED_HEADING = re.compile(r"^(\d+(?:\.\d+)+|\d+\.)\.?\s+(\D.{0,140})$")
_REFERENCE_START = re.compile(
    r"^\[\d+\]|^\d+\.\s|^.{1,150}?\((?:\d{4}[a-z]?|n\.d\.|s\.f\.)\)(?:\.|\s+[^\W\d_])"
)
_FIRST_NUMBER = re.compile(r"^(?:\[1\]|1\.\s)")
_ENTRY_NUMBER = re.compile(r"^\[?(\d+)(?:\]|\.\s)")
_MAX_NUMBER_STEP = 3  # a number can be lost, but a larger step is a page or a volume
_DOI = re.compile(r"\b10\.\d{4,9}/[^\s<>\"'\u200b]+", re.IGNORECASE)
_LICENSE = re.compile(
    r"(?:\b(?:CC|Creative Commons)\s+(?:BY(?:[- ](?:NC|ND|SA))*|0)\s*\)?\s*"
    r"(?:\d+\.\d+)?|creativecommons\.org/(?:licenses|publicdomain)/\S+)",
    re.IGNORECASE,
)
_PAGES = re.compile(
    r"\b(?:pages?|pp?\.|p[aá]ginas?)\s*:?\s*(\d+\s*[\u2013\u2014-]\s*\d+)",
    re.IGNORECASE,
)
_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
_AFFILIATION = re.compile(
    r"^(?:\d+\s+)?(?:universit\w*|universidad|institut\w*|department|faculty|"
    r"centro|school|college|laborator\w*|facultad)\b",
    re.IGNORECASE,
)


def text_key(text: str) -> str:
    """Ignore typography and spacing introduced during PDF extraction and cleanup."""
    text = unicodedata.normalize("NFKC", text).casefold()
    return "".join(char for char in text if char.isalnum())


@dataclass(frozen=True)
class Bibliography:
    title: str
    authors: str = ""
    affiliation: str = ""
    publication: str = ""
    pages: str = ""
    doi: str = ""
    license: str = ""
    url: str = ""
    year: str = ""
    chapter: str = ""


@dataclass(frozen=True)
class PaperTable:
    number: str
    caption: str
    rows: list[list[str | None]]
    note: str = ""
    widths: tuple[float, ...] = ()
    spans: tuple[tuple[int, int, int, int], ...] = ()


class _Previous(NamedTuple):
    """The last part of a table on the previous page, with its caption."""

    area: Box
    table: PaperTable
    ended: bool  # above another table, so only a caption can continue it


@dataclass
class PaperPDF:
    bibliography: Bibliography
    headings: dict[str, int] = field(default_factory=dict)
    tables: dict[str, PaperTable] = field(default_factory=dict)
    references: list[str] = field(default_factory=list)
    # 1-based page number -> grid boxes of the tables read from that page.
    table_boxes: dict[int, list[Box]] = field(default_factory=dict)
    tagged_headings: bool = False  # heading levels come from the PDF structure tree
    # 1-based page number -> normalized texts of standalone bold lines.
    heading_lines: dict[int, set[str]] = field(default_factory=dict)


def table_caption(text: str) -> re.Match[str] | None:
    """Return a candidate for layout detection or a known caption block."""
    return TABLE_CAPTION.fullmatch(text) or _SPACED_CAPTION.fullmatch(text)


def translated_table_title(text: str, number: str) -> str:
    """Use the source number to disambiguate a dash before a numeric title."""
    label = re.escape(number.replace("\u2013", "-"))
    if match := re.match(
        rf"{_TABLE_PREFIX}{label}-\s*", text.replace("\u2013", "-"), re.IGNORECASE
    ):
        return text[match.end() :]
    caption = table_caption(text) or _PLAIN_CAPTION.fullmatch(text)
    return (caption[2] or "") if caption else text


def aligned_table_caption(
    source: str, translation: str, paper: PaperPDF
) -> re.Match[str] | None:
    """Distinguish "Table 1 Descriptive statistics" from "Table 1 shows ..."."""
    if match := TABLE_CAPTION.fullmatch(source):
        return match
    compound = _SPACED_CAPTION.fullmatch(source)
    match = compound or _PLAIN_CAPTION.fullmatch(source)
    if not match:
        return None
    # The PDF grid records only the first line of a wrapped caption.
    grid = paper.tables.get(match[1])
    if grid and (title := _title(grid.caption)):
        if not _title(match[2]).startswith(title):
            return None
        if compound:
            return match
    # Otherwise the translated label decides, so --tables works without a grid.
    # In prose a Korean particle normally follows the number ("표 3.1에서").
    if _JOINT_REFERENCE.match(match[2]):
        return None
    translated = table_caption(translation)
    if not translated and not _KOREAN_SENTENCE.search(translation):
        translated = _PLAIN_CAPTION.fullmatch(translation)
    same_number = translated and (
        translated[1].replace("\u2013", "-") == match[1].replace("\u2013", "-")
    )
    return match if same_number else None


def _info(pdf: pdfplumber.PDF) -> dict[str, str]:
    return {
        key.casefold(): " ".join(value.split())
        for key, value in pdf.metadata.items()
        if isinstance(value, str) and value.strip()
    }


def _doi(text: str) -> str:
    match = _DOI.search(text)
    if not match:
        return ""
    doi = match[0].rstrip(".,;:")
    return doi.removesuffix(")") if doi.count(")") > doi.count("(") else doi


def _cover_bibliography(pdf: pdfplumber.PDF) -> Bibliography:
    info = _info(pdf)
    cover, *front = pdf.pages[:2]
    first = cover.extract_text_lines()
    chapter = next(
        (
            m[1]
            for line in first
            if (m := re.match(r"^Chapter\s+(\d+)\b", line["text"], re.IGNORECASE))
        ),
        "",
    )
    # Read both columns of a chapter cover in order. Front matter on a single
    # page stays in its normal line order.
    if chapter:
        center = (cover.bbox[0] + cover.bbox[2]) / 2
        cover_text = "\n".join(
            cover.crop((left, cover.bbox[1], right, cover.bbox[3])).extract_text()
            for left, right in ((cover.bbox[0], center), (center, cover.bbox[2]))
        )
    else:
        cover_text = cover.extract_text()
    front_lines = [line["text"] for page in front for line in page.extract_text_lines()]
    title = info.get("title", "")
    if not title:
        title_pages = front if chapter and front else [cover]
        title = max(
            (
                line
                for line in title_pages[0].extract_text_lines()
                if line["chars"] and len(line["text"].split()) >= _MIN_TITLE_WORDS
            ),
            key=lambda line: max(char["size"] for char in line["chars"]),
            default={"text": ""},
        )["text"]
    publication = (
        info.get("publication") or info.get("journal") or info.get("booktitle", "")
    )
    if not publication and chapter:
        cover_lines = cover_text.splitlines()
        publication = next(
            (
                cover_lines[i - 1]
                for i, line in enumerate(cover_lines)
                if i and re.match(r"^ISBN\s*:", line, re.IGNORECASE)
            ),
            "",
        )
    title_key = text_key(title)
    front_page = front_lines if chapter else [line["text"] for line in first]
    title_index = next(
        (i for i, line in enumerate(front_page) if text_key(line) == title_key), -1
    )
    affiliations: list[str] = []
    for line in front_page[title_index + 1 :]:
        if ABSTRACT.match(line):
            break
        if _AFFILIATION.match(line):
            affiliations.append(line)
    front_text = f"{cover_text}\n" + "\n".join(front_lines[:40])
    doi = _doi(info.get("doi", "")) or _doi(front_text)
    license_match = _LICENSE.search(" ".join(front_text.split()))
    license_text = (
        info.get("license")
        or info.get("rights")
        or (license_match[0].replace(")", "").strip() if license_match else "")
    )
    pages = _PAGES.search(front_text)
    copyright_year = re.search(
        r"(?:©|copyright)\s*(?:\(c\)\s*)?((?:19|20)\d{2})", front_text, re.IGNORECASE
    )
    date = _YEAR.search(info.get("publicationdate", "") or info.get("year", ""))
    url = info.get("url", "")
    if doi and not url:
        url = f"https://doi.org/{doi}"
    return Bibliography(
        title=title,
        authors=info.get("author", ""),
        affiliation=info.get("affiliation") or " / ".join(affiliations),
        publication=publication,
        pages=info.get("pages")
        or (re.sub(r"\s*[\u2013\u2014-]\s*", "\u2013", pages[1]) if pages else ""),
        doi=doi,
        license=license_text,
        url=url,
        year=date[0] if date else (copyright_year[1] if copyright_year else ""),
        chapter=chapter,
    )


def is_reference_heading(text: str) -> bool:
    return REFERENCES.fullmatch(_HEADING_MARKUP.sub("", text)) is not None


def is_back_matter_heading(text: str) -> bool:
    return _BACK_MATTER.fullmatch(_HEADING_MARKUP.sub("", text)) is not None


def follows_references(text: str) -> bool:
    return bool(
        is_back_matter_heading(text)
        or table_caption(text)
        or FIGURE_CAPTION.match(text)
        or _PUBLISHER_NOTE.match(_HEADING_MARKUP.sub("", text))
    )


def heading_level(text: str, chapter: str, headings: dict[str, int]) -> int:
    """Keep explicit levels and recognize chapter-relative section numbering."""
    marked = re.match(r"^(#{1,3})\s+", text)
    if marked:
        return len(marked[1])
    detected = headings.get(text_key(text), 0)
    main_title = re.split(r"[.:]", text, maxsplit=1)[0]
    if (
        _MAIN_HEADING.fullmatch(text)
        or is_back_matter_heading(text)
        or (detected and _MAIN_HEADING.fullmatch(main_title))
    ):
        return 1
    numbered = _NUMBERED_HEADING.fullmatch(text)
    if numbered and (detected or not text.endswith((".", "?", "!"))):
        parts = numbered[1].removesuffix(".").split(".")
        if len(parts) > 1 and parts[0] == chapter:
            parts = parts[1:]
        return min(len(parts), 3)
    return detected


def heading_levels(
    sources: list[str], chapter: str, headings: dict[str, int], *, tagged: bool = False
) -> list[int]:
    """``heading_level`` per block, inferring groups when the PDF has one level.

    Some books set every section heading in one bold font, so each is detected
    at level 2. Then a detected heading directly followed by another detected
    heading is a group (level 2), and the detected headings after it are its
    leaves (level 3) until the next level-1 heading. Inference starts at the
    first level-1 heading, so a bold title and abstract open no group, and never
    runs when the PDF tags its headings (``tagged``). Page markers do not break
    adjacency; explicit ``#`` markup and numbered headings keep their levels.
    """
    levels = [heading_level(text, chapter, headings) for text in sources]
    if tagged or set(headings.values()) != {2}:
        return levels
    detected = [
        level == 2  # noqa: PLR2004
        and headings.get(text_key(text)) == 2  # noqa: PLR2004
        and not _HEADING_MARKUP.match(text)
        and not _NUMBERED_HEADING.fullmatch(text)
        for text, level in zip(sources, levels, strict=True)
    ]
    content = [i for i, text in enumerate(sources) if not _PAGE_MARKER.fullmatch(text)]
    in_section = in_group = False
    for i, following in zip(content, [*content[1:], None], strict=True):
        if levels[i] == 1:
            in_section, in_group = True, False
        elif not in_section:
            continue
        elif detected[i] and following is not None and detected[following]:
            in_group = True
        elif detected[i] and in_group:
            levels[i] = 3
    return levels


def _bold_heading(line: dict[str, Any]) -> bool:
    chars = [char for char in line["chars"] if char["text"].isalnum()]
    return bool(chars) and all(
        re.search(r"bold|black|demi", char["fontname"], re.IGNORECASE) for char in chars
    )


def _table_grid(table: Table, number: str, caption: str, note: str) -> PaperTable:
    rows = [
        [None if cell is None else " ".join(cell.split()) for cell in row]
        for row in table.extract()
    ]
    xs = [col.bbox[0] for col in table.columns] + [table.bbox[2]]
    ys = [row.bbox[1] for row in table.rows] + [table.bbox[3]]
    spans = []
    for row_index, row in enumerate(table.rows):
        for col_index, box in enumerate(row.cells):
            if box is None:
                continue
            end_col = min(range(len(xs)), key=lambda i: abs(xs[i] - box[2])) - 1
            end_row = min(range(len(ys)), key=lambda i: abs(ys[i] - box[3])) - 1
            if end_row > row_index or end_col > col_index:
                spans.append((row_index, col_index, end_row, end_col))
    widths = tuple(right - left for left, right in pairwise(xs))
    return PaperTable(number, caption, rows, note, widths, tuple(spans))


def _in_column(line: dict[str, Any], box: Box, gutter: float | None) -> bool:
    """Return whether the line reaches the column, or the two columns, of the box."""
    if gutter is None:
        return True
    edge = gutter - _GUTTER_SLACK
    left, _, right, _ = _box(line)
    if box[0] < edge:
        return box[2] > gutter + _GUTTER_SLACK or left < edge
    return right > gutter


def _table_note(lines: list[dict[str, Any]], box: Box, gutter: float | None) -> str:
    below = [
        line
        for line in lines
        if line["top"] >= box[3] and _in_column(line, box, gutter)
    ]
    if not below or not (note := TABLE_NOTE.fullmatch(below[0]["text"])):
        return ""
    first, *rest = below
    chunks = [note[1]]
    last = first
    line_height = first["bottom"] - first["top"]
    for line in rest:
        if gutter is not None and line["x0"] >= first["x1"]:
            continue  # the other column, below a table that spans both
        if (
            is_reference_heading(line["text"])
            or table_caption(line["text"])
            or line["top"] - last["bottom"] > line_height * _NOTE_GAP_FRACTION
            or abs(line["x0"] - first["x0"]) > _NOTE_LINE_ALIGNMENT
            or _bold_heading(line)
        ):
            break
        chunks.append(line["text"])
        last = line
    return " ".join(chunks)


def _split_line(
    line: dict[str, Any], gutter: float | None = None, *, every: bool = False
) -> list[dict[str, Any]]:
    """Split a line that joins the text of two columns.

    pdfplumber joins all text at one height. Cut it only at gaps wider than the
    text is high: before a table caption, at ``gutter``, or at ``every`` such gap.
    """
    # A ligature repeats its character object once per letter.
    chars = sorted(
        {id(char): char for char in line["chars"]}.values(), key=lambda c: c["x0"]
    )
    cuts = [0]
    end = chars[0]["x1"] if chars else 0
    for index, (before, char) in enumerate(pairwise(chars), 1):
        height = max(c["bottom"] - c["top"] for c in (before, char))
        if char["x0"] - end > height and (
            every
            or (gutter is not None and end <= gutter <= char["x0"] + _GUTTER_SLACK)
            or table_caption(extract_text(chars[index:]))
        ):
            cuts.append(index)
        end = max(end, char["x1"])
    if len(cuts) == 1:
        return [line]
    parts = []
    for start, stop in pairwise([*cuts, len(chars)]):
        part = chars[start:stop]
        x0, top, x1, bottom = objects_to_bbox(part)
        text = " ".join(extract_text(part).split())
        parts.append(
            {
                "text": text,
                "x0": x0,
                "top": top,
                "x1": x1,
                "bottom": bottom,
                "chars": part,
            }
        )
    return parts


def _box(line: dict[str, Any]) -> Box:
    return line["x0"], line["top"], line["x1"], line["bottom"]


def _inside(line: dict[str, Any], box: Box) -> bool:
    x0, top, x1, bottom = _box(line)
    x, y = (x0 + x1) / 2, (top + bottom) / 2
    return box[0] <= x <= box[2] and box[1] <= y <= box[3]


def _gutter(page: Page, lines: list[dict[str, Any]], grids: list[Box]) -> float | None:
    """Return where the right column of a two-column page starts, if it has one.

    Text outside the grids shows it when more lines start there than run across
    it. A page with little text shows it by a grid that stands right of another, or
    by lines of which some are too short to tell them from parts of a table note.
    """
    left, _, right, _ = page.bbox
    low, high = (left + part * (right - left) for part in _GUTTER_BAND)
    split = [_split_line(line, every=True) for line in lines]
    text = [
        _box(part)
        for parts in split
        for part in parts
        if not any(_inside(part, box) for box in grids)
    ]
    wide = _MIN_LINE_FRACTION * (right - left)
    starts = Counter(
        round(x0) for x0, _, x1, _ in text if low < x0 < high and x1 - x0 >= wide
    )

    def most_common(counts: Counter[int]) -> int | None:
        if not counts:
            return None
        start, count = counts.most_common(1)[0]
        across = sum(
            box[0] < start - _GUTTER_SLACK and box[2] > start + _GUTTER_SLACK
            for box in text + grids * _GRID_WEIGHT
        )
        return start if count >= _MIN_COLUMN_LINES and count > across else None

    if (start := most_common(starts)) is not None:
        return start
    sides = [
        (box[0], max(ends), box[1])
        for box in grids
        if low < box[0] < high
        and (ends := [other[2] for other in grids if other[2] <= box[0]])
    ]
    if not sides:
        # Parts of a note always follow other text of their line.
        alone = {
            round(line["x0"])
            for line, *more in split
            if not more and not any(_inside(line, box) for box in grids)
        }
        columns = {
            x0 for x0, count in starts.items() if count >= _MIN_WIDE_LINES
        } & alone
        return most_common(
            Counter(x for x0, _, _, _ in text if (x := round(x0)) in columns)
        )
    start_of_grid, end_of_left, top = min(sides)
    # The grid can be indented in its column. Text further left is in the left one,
    # but the caption of the grid is not.
    nearest = max(end_of_left, start_of_grid - _MAX_GRID_INDENT)
    indents = [x0 for x0, _, _, _ in text if nearest < x0 <= start_of_grid]
    captions = [
        line["x0"]
        for line in lines
        if end_of_left < line["x0"] <= start_of_grid
        and 0 <= top - line["bottom"] <= _MAX_CAPTION_GAP
        and table_caption(line["text"])
    ]
    return min(indents + captions, default=start_of_grid)


def _same_column(a: Box, b: Box) -> bool:
    return a[0] < b[2] and b[0] < a[2]


def _ended(number: str, area: Box, found: list[tuple[Box, Box, PaperTable]]) -> bool:
    """Return whether a table ended above the next table of its column.

    A table that the page break cut can stand directly above a table set at the
    page bottom. With more space between them, it had room to go on and did not.
    """
    gaps = [
        other[1] - area[3]
        for _, other, table in found
        if table.number != number and _same_column(other, area) and other[1] >= area[3]
    ]
    return min(gaps, default=0) > _PAGE_BREAK_SLACK


def _continued_table(
    box: Box,
    header: list[str | None],
    previous: list[_Previous],
    *,
    paired: bool,
) -> PaperTable | None:
    """Return the table of the previous page whose header this grid repeats.

    A table that ended above another one does not continue. When several others have
    that header, the one that ends lowest continues, unless another stands beside it
    in this grid's own column. That one continues when the page break cut both: they
    end close together, or ``paired`` says that both columns go on with this header.
    Otherwise the table that starts first does.
    """
    matches = [
        item for item in previous if item[1].rows[0] == header and not item.ended
    ]
    if not matches:
        return None
    lowest = max(matches, key=lambda item: item[0][3])
    beside = [item for item in matches if item[0][3] > lowest[0][1]]
    own = max(
        (item for item in beside if _same_column(item[0], box)),
        key=lambda item: item[0][3],
        default=lowest,
    )
    if paired or own[0][3] > lowest[0][3] - _PAGE_BREAK_SLACK:
        return own[1]
    return min(own, lowest, key=lambda item: item[0][1])[1]


def _table_in_left_column(
    box: Box,
    header: list[str | None],
    found: list[tuple[Box, Box, PaperTable]],
    unread: list[Box],
    previous: list[_Previous],
) -> tuple[Box, PaperTable] | None:
    """Return the last table left of this grid if it starts here with this header.

    A caption in ``unread``, which has no grid, can name a later table.
    """
    left = [
        (side, table) for side, _, table in found if table.number and side[2] <= box[0]
    ]
    if not left:
        return None
    side, table = max(left, key=lambda item: item[0][3])
    # A part of a table of the previous page is no start.
    if (
        table.rows[0] != header
        or any(table.number == other.number for _, other, _ in previous)
        or any(line[0] < box[0] and line[1] >= side[3] for line in unread)
    ):
        return None
    return side, table


def _captioned_tables(
    page: Page,
    lines: list[dict[str, Any]],
    previous: list[_Previous],
    known: Iterable[str],
) -> Iterator[tuple[Box, Box, PaperTable]]:
    """Yield the page's tables as grid box, box with the caption, and table.

    ``previous`` holds the tables that may continue here, with their caption boxes.
    """
    found, unread = _page_tables(page, lines, previous, known)
    for box, area, table in found:
        if table.number:
            yield box, area, table
            continue
        # A captionless table is a continuation only when its top row repeats a
        # header from the previous page or from the last table of the left column.
        # Other tables require their own caption.
        header = table.rows[0]
        paired = any(
            not other.number and other.rows[0] == header and not _same_column(box, side)
            for side, _, other in found
        )
        original = _continued_table(box, header, previous, paired=paired)
        beside = _table_in_left_column(box, header, found, unread, previous)
        # When both have the header, the one beside goes on if its column cut it.
        cut = (1 - _CONTINUATION_PAGE_FRACTION) * page.height
        if beside and (original is None or beside[0][3] > cut):
            original = beside[1]
        if original:
            yield (
                box,
                area,
                replace(table, number=original.number, caption=original.caption),
            )


def _marked(caption: re.Match[str]) -> bool:
    # TABLE_CAPTION allows only a "(continued)" mark in brackets after the number.
    return caption.string[caption.end(1) :].lstrip().startswith("(") or bool(
        _CONTINUED_MARK.search(caption[2] or "")
    )


def _title(caption: str) -> str:
    return text_key(_CONTINUED_WORD.sub("", _CONTINUED_MARK.sub("", caption)))


def _restarts(
    grid: Table, match: re.Match[str], original: PaperTable, *, below_part: bool
) -> bool:
    """Return whether a caption gives the number of ``original`` to a new table.

    A chapter or an appendix can start its table numbers again. A part of the same
    table says so, repeats the header or the caption, or has only the number. The
    header proves nothing ``below_part``, a part of the table in the same column.
    """
    title = _title(match[2] or "")
    return (
        bool(title)
        and title != _title(original.caption)
        and not _marked(match)
        and (below_part or _table_grid(grid, "", "", "").rows[0] != original.rows[0])
    )


def _continues(grid: Table, header: list[str | None], *, marked: bool) -> bool:
    if len(header) != len(grid.columns):
        return False
    return marked or _table_grid(grid, "", "", "").rows[0] == header


def _reading_order(
    found: list[tuple[Box, Box, PaperTable]],
) -> list[tuple[Box, Box, PaperTable]]:
    """Move a part of a table behind the parts in the columns left of it."""
    return sorted(
        found,
        key=lambda item: any(
            other.number == item[2].number and box[2] <= item[0][0]
            for box, _, other in found
        ),
    )


def _page_tables(
    page: Page,
    lines: list[dict[str, Any]],
    previous: list[_Previous],
    known: Iterable[str],
) -> tuple[list[tuple[Box, Box, PaperTable]], list[Box]]:
    """Read captioned grids, and captionless ones at the page top with no number.

    Also return the boxes of the captions that have no grid.
    """
    found: list[tuple[Box, Box, PaperTable]] = []
    # Finding grids is slow, so skip a page that names no table anywhere.
    if not previous and not any(_TABLE_LABEL.search(line["text"]) for line in lines):
        return found, []
    lines = [part for line in lines for part in _split_line(line)]
    grids = sorted(page.find_tables(), key=lambda value: value.bbox[1])
    gutter = _gutter(page, lines, [grid.bbox for grid in grids])
    lines = [part for line in lines for part in _split_line(line, gutter)]
    captions = [(line, m) for line in lines if (m := table_caption(line["text"]))]
    earlier: list[Box] = []
    claimed: list[dict[str, Any]] = []
    numbers = set(known)
    continuing = {table.number: table for _, table, _ in previous}
    # Captioned grids of this page by number, to join a table that goes on in the
    # other column. The part on the right can stand higher and so be read first.
    parts: dict[str, list[tuple[Box, PaperTable, bool]]] = defaultdict(list)

    def goes_on(grid: Table, match: re.Match[str]) -> bool:
        number, marked, title = match[1], _marked(match), _title(match[2] or "")

        def joins(table: PaperTable, *, marked: bool) -> bool:
            # A part can also repeat the caption alone.
            same_title = bool(title) and title == _title(table.caption)
            return _continues(grid, table.rows[0], marked=marked or same_title)

        original = continuing.get(number)
        if original and joins(original, marked=marked):
            return True
        # Two grids of one column with one number are not parts of one table.
        return not any(
            _same_column(box, grid.bbox) for box, _, _ in parts[number]
        ) and any(
            joins(table, marked=marked or other_marked)
            for _, table, other_marked in parts[number]
        )

    def read_boxes(number: str) -> list[Box]:
        original = continuing.get(number)
        return [
            box
            for box, _, table in found
            if (
                table.number == number
                if table.number
                else original is not None
                and _continued_table(box, table.rows[0], previous, paired=False)
                is original
            )
        ]

    def only_in_column(grid: Table, number: str) -> bool:
        boxes = read_boxes(number)
        return bool(boxes) and all(_same_column(box, grid.bbox) for box in boxes)

    for grid in grids:
        left, top, right, bottom = grid.bbox
        # On a two-column page, only grids and captions in this grid's own column
        # count. A caption that spans both columns goes to the first grid below it.
        previous_bottom = max(
            (box[3] for box in earlier if _same_column(box, grid.bbox)),
            default=page.bbox[1],
        )
        # Beside another grid, a number already read is a table only when it goes
        # on from the previous page or the other column: it says so, or repeats
        # the caption or the header. A third grid with the number of a table that
        # starts on this page and has two parts is an error, so it stays a match.
        # So does a number that this page has only in this grid's own column.
        beside = earlier[-1][3] if earlier else page.bbox[1]
        above = [
            (line, match)
            for line, match in captions
            if line not in claimed
            and previous_bottom <= line["top"] < top
            and top - line["bottom"] <= _MAX_CAPTION_GAP
            and line["x0"] < right
            and line["x1"] > left
        ]
        matches = [
            (line, match)
            for line, match in above
            if not (
                line["top"] < beside
                and match[1] in numbers
                and (match[1] in continuing or len(parts[match[1]]) < _MAX_PAGE_PARTS)
                and not goes_on(grid, match)
                and not only_in_column(grid, match[1])
            )
        ]
        earlier.append(grid.bbox)
        area = grid.bbox
        if matches:
            line, match = matches[-1]
            number, caption = match[1], match[2] or ""
            original = continuing.get(number)
            if (
                _restarts(
                    grid,
                    match,
                    original,
                    below_part=any(
                        _same_column(box, grid.bbox) for box in read_boxes(number)
                    ),
                )
                if original
                else number in numbers and not goes_on(grid, match)
            ):
                msg = f"PDF에 표 {number} 번호가 중복됩니다."
                raise ValueError(msg)
            claimed.append(line)
            area = (left, line["top"], right, bottom)
            numbers.add(number)
        elif not above and top < page.height * _CONTINUATION_PAGE_FRACTION:
            number = caption = ""
        else:
            continue
        table = _table_grid(
            grid, number, caption, _table_note(lines, grid.bbox, gutter)
        )
        found.append((grid.bbox, area, table))
        if matches:
            parts[number].append((grid.bbox, table, _marked(match)))
    return found, [_box(line) for line, _ in captions if line not in claimed]


def _repeated_rows(original: PaperTable, continuation: PaperTable) -> int:
    """Count the rows at the top of a part that repeat the header of the table.

    The first row is a header when it repeats, and so are the rows that its merged
    cells reach. Another row that repeats can be data when it holds a value.
    """
    reach = max(
        (last for first, _, last, _ in continuation.spans if not first), default=0
    )

    def repeats(row: int) -> bool:
        cells = continuation.rows[row]
        return original.rows[row] == cells and (
            row <= reach or not any(_VALUE.match(cell or "") for cell in cells)
        )

    shared = min(len(original.rows), len(continuation.rows))
    count = sum(1 for _ in takewhile(repeats, range(shared)))
    # A part has a row of its own below a header of several rows.
    if count > 1 and count == len(continuation.rows):
        count -= 1
    # A merged cell goes as a whole or not at all.
    while any(first < count <= last for first, _, last, _ in continuation.spans):
        count -= 1
    return count


def _extend_table(original: PaperTable, continuation: PaperTable) -> PaperTable:
    if len(original.rows[0]) != len(continuation.rows[0]):
        msg = f"표 {original.number}의 이어지는 쪽에서 열 수가 바뀌었습니다."
        raise ValueError(msg)
    skip = _repeated_rows(original, continuation)
    shift = len(original.rows) - skip
    spans = tuple(
        (first + shift, left, last + shift, right)
        for first, left, last, right in continuation.spans
        if first >= skip
    )
    notes = dict.fromkeys(note for note in (original.note, continuation.note) if note)
    return replace(
        original,
        rows=original.rows + continuation.rows[skip:],
        note=" ".join(notes),
        spans=original.spans + spans,
    )


class _NestedContent(PDFPageAggregatorWithMarkedContent):
    """Give text after a span, such as a tab, the ID of the content around it.

    pdfplumber forgets that ID when marked content without an ID starts inside. The
    span itself keeps no ID: it can hold spaces that only let a URL break.
    """

    def __init__(self, page: Page) -> None:
        pdf = page.pdf
        super().__init__(pdf.rsrcmgr, page.page_number, pdf.laparams)
        self._around: list[int | None] = []

    def begin_tag(self, tag: PSLiteral, props: Any = None) -> None:
        around = self.cur_mcid
        super().begin_tag(tag, props)
        # Content with its own ID ends the text of the content around it.
        self._around.append(around if self.cur_mcid is None else None)

    def end_tag(self) -> None:
        super().end_tag()
        self.cur_mcid = self._around.pop() if self._around else None


def _read_layout(page: Page) -> None:
    """Read the page as ``page.layout`` does on first use, with ``_NestedContent``."""
    device = _NestedContent(page)
    try:
        PDFPageInterpreter(page.pdf.rsrcmgr, device).process_page(page.page_obj)
    except Exception as error:
        raise PdfminerException(error) from error
    page._layout = device.get_result()


def _structure(pdf: pdfplumber.PDF) -> list[dict[str, Any]]:
    """Return the tags that hold marked content, as a tree.

    ``pdf.structure_tree`` also copies the layout attributes of each tag, which fails
    when they point back into the file, and it drops the page that a reference to
    marked content names.
    """
    root = resolve1(pdf.doc.catalog.get("StructTreeRoot")) or {}
    roles = resolve1(root.get("RoleMap")) or {}
    pages = {page.page_obj.pageid: page.page_number for page in pdf.pages}
    seen: set[int] = set()

    def page_of(obj: dict[str, Any]) -> int | None:
        return pages.get(getattr(obj.get("Pg"), "objid", None))

    def read(parent: dict[str, Any], node: dict[str, Any]) -> dict[str, Any]:
        kids = resolve1(parent.get("K"))
        for ref in kids if isinstance(kids, list) else [parent.get("K")]:
            if isinstance(ref, PDFObjRef):
                if ref.objid in seen:
                    continue
                seen.add(ref.objid)
            kid = resolve1(ref)
            if isinstance(kid, int):
                node["content"].append((page_of(parent), kid))
            elif isinstance(kid, dict) and "MCID" in kid:
                # Text that goes on over a page break names its own page.
                page = page_of(kid) or page_of(parent)
                node["content"].append((page, kid["MCID"]))
            elif isinstance(ref, PDFObjRef) and isinstance(kid, dict) and "S" in kid:
                # A tag is always a reference, so ``seen`` ends every loop.
                kind = literal_name(kid["S"])
                child: dict[str, Any] = {
                    "type": literal_name(roles.get(kind, _TAG_NAMES.get(kind, kind))),
                    "content": [],
                    "children": [],
                }
                if read(kid, child)["content"] or child["children"]:
                    node["children"].append(child)
        return node

    tree: list[dict[str, Any]] = read(root, {"content": [], "children": []})["children"]
    return tree


def _nodes(tree: list[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    for node in tree:
        yield node
        yield from _nodes(node.get("children", []))


class _Block(NamedTuple):
    position: tuple[int, float]  # page number and top
    left: float
    right: float
    bottom: float
    text: str
    heading: bool


def _holds(node: dict[str, Any], kinds: Collection[str]) -> bool:
    return any(child["type"] in kinds for child in _nodes(node.get("children", [])))


def _tagged_nodes(tree: list[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    """Yield headings, paragraphs and list items, each content once."""
    for node in tree:
        kind, children = node["type"], node.get("children", [])
        if kind not in _BLOCK_TAGS:
            yield from _tagged_nodes(children)
        elif kind in _HEADING_TAGS or not _holds(
            node, _BLOCK_TAGS if kind == "P" else _HEADING_TAGS
        ):
            yield node
        else:
            # Some producers put a whole list in one paragraph. Keep the text beside it.
            loose = {**node, "children": []}
            for child in children:
                if child["type"] in _BLOCK_TAGS or _holds(child, _BLOCK_TAGS):
                    yield loose
                    inner = child["type"] if child["type"] in _BLOCK_TAGS else "P"
                    yield from _tagged_nodes([{**child, "type": inner}])
                    loose = {"type": "P", "content": [], "children": []}
                else:
                    loose["children"].append(child)
            yield loose


def _tag_columns(
    node: dict[str, Any], chars: dict[tuple[int, int], list[dict[str, Any]]]
) -> list[list[dict[str, Any]]]:
    """Return the characters of a tag, split where its text goes on in a column."""
    content = {key for span in _nodes([node]) for key in span["content"]} & chars.keys()
    columns: list[list[dict[str, Any]]] = []
    top = right = 0.0
    # The IDs follow the text, also where a link or a hyphen has its own tag.
    for char in (char for key in sorted(content) for char in chars[key]):
        same_page = columns and columns[-1][0]["page_number"] == char["page_number"]
        if same_page and (char["bottom"] > top or char["x0"] < right):
            columns[-1].append(char)
            top, right = min(top, char["top"]), max(right, char["x1"])
        else:
            columns.append([char])
            top, right = char["top"], char["x1"]
    return columns


def _later_columns(page: Page, lines: list[dict[str, Any]]) -> list[float]:
    """Return from where on text is in the second and in the third column."""
    gutter = _gutter(page, lines, [])
    if gutter is None:
        return []
    middle = (page.bbox[0] + page.bbox[2]) / 2
    parts = [part for line in lines for part in _split_line(line, every=True)]
    starts = Counter(round(part["x0"]) for part in parts)
    if gutter < middle - _GUTTER_SLACK:
        # The columns of a page with three are equally wide.
        first = max(starts, key=lambda x: (x < gutter, starts[x]))
        third = 2 * gutter - first
        near = (n for x, n in starts.items() if abs(x - third) < _GUTTER_SLACK)
        if sum(near) >= _MIN_COLUMN_LINES:
            # A number hangs to the left of the text of its entry.
            return [gutter - 2 * _GUTTER_SLACK, third - 2 * _GUTTER_SLACK]
    # A heading across both columns starts left of the middle, and the second column
    # does not. The first column can end right of the middle.
    second = min(
        (x for x in starts if middle - _GUTTER_SLACK <= x <= gutter), default=middle
    )
    return [max(middle, second) - _GUTTER_SLACK]


def _reading_position(
    block: _Block, later_columns: dict[int, list[float]]
) -> tuple[int, int, float]:
    page, top = block.position
    return page, sum(block.left >= x for x in later_columns.get(page, [])), top


def _column_blocks(
    pages: list[Page],
    lines_by_page: list[list[dict[str, Any]]],
    later_columns: dict[int, list[float]],
) -> list[_Block]:
    """Return the lines from the last References heading on, in reading order.

    Add the columns of each page read to ``later_columns``.
    """
    blocks: list[_Block] = []
    for page, lines in zip(reversed(pages), reversed(lines_by_page), strict=True):
        parts = lines
        later_columns[page.page_number] = _later_columns(page, lines)
        for start in later_columns[page.page_number]:
            parts = [
                part
                for line in parts
                for part in _split_line(line, start + _GUTTER_SLACK)
            ]
        found = []
        for part in parts:
            text = part["text"]
            # Do not take the letters of a widely spaced heading for words.
            if not is_reference_heading(text) and not follows_references(text):
                text = extract_text(part["chars"], x_tolerance_ratio=_WORD_GAP)
            position = (page.page_number, part["top"])
            text = " ".join(text.split())
            box = part["x0"], part["x1"], part["bottom"]
            found.append(_Block(position, *box, text, heading=False))
        found.sort(key=lambda block: _reading_position(block, later_columns))
        blocks = found + blocks
        for index in reversed(range(len(found))):
            if is_reference_heading(found[index].text):
                return blocks[index:]
    return []


def _heads_both_columns(
    heading: _Block, lines: list[_Block], later_columns: dict[int, list[float]]
) -> bool:
    """Tell whether a heading in the first column stands above both columns.

    Then the second column makes room for it, or the text below runs across.
    """
    page, top = heading.position
    second = min(later_columns[page], default=math.inf)
    if heading.left >= second:
        return False
    on_page = [line for line in lines if line.position[0] == page]
    below_heading = (line for line in on_page if line.position > heading.position)
    following = next((line for line in below_heading if line.left < second), heading)
    if following.right > second + 2 * _GUTTER_SLACK:
        return True
    tops = [line.position[1] for line in on_page if line.left >= second]
    above = max((y for y in tops if y < top - _LINE_SLACK), default=None)
    below = min((y for y in tops if y >= top - _LINE_SLACK), default=None)
    return (
        above is not None
        and below is not None
        and below - above > _SECTION_GAP > below - top
    )


def _join_reference(text: str) -> str:
    # A wrapped URL continues on the next line, but not with a table caption.
    text = re.sub(
        rf"(https?://\S*)\n(?=\S)(?!{_TABLE_LABEL.pattern})",
        r"\1",
        text,
        flags=re.IGNORECASE,
    )
    return " ".join(text.split())


def _flat_references(lines: list[str]) -> list[str]:
    numbered = any(_FIRST_NUMBER.match(line) for line in lines)
    entries: list[list[str]] = []
    matches = [_ENTRY_NUMBER.match(line) for line in lines]
    numbers = [int(match[1]) if match else 0 for match in matches]
    last = 0
    for index, line in enumerate(lines):
        if numbered:
            # A line in a numbered list can also start with a page or end with a year.
            number = numbers[index]
            starts = 0 < number - last <= _MAX_NUMBER_STEP
            if starts and number > last + 1:
                # No number is lost when the next one still comes before the others.
                following = (n for n in numbers[index:] if n in (last + 1, number + 1))
                starts = next(following, None) != last + 1
            last = number if starts else last
        else:
            starts = _REFERENCE_START.match(line) is not None
        if starts or not entries:
            entries.append([line])
        else:
            entries[-1].append(line)
    return [_join_reference("\n".join(entry)) for entry in entries]


def _tagged_content(pdf: pdfplumber.PDF, headings: dict[str, int]) -> list[_Block]:
    tree = _structure(pdf)
    if not tree:
        return []
    chars: dict[tuple[int, int], list[dict[str, Any]]] = defaultdict(list)
    for page in pdf.pages:
        for char in page.chars:
            if char.get("mcid") is not None:
                chars[page.page_number, char["mcid"]].append(char)

    blocks = []
    for node in _tagged_nodes(tree):
        columns = _tag_columns(node, chars)
        text = "\n".join(
            extract_text(column, x_tolerance_ratio=_WORD_GAP) for column in columns
        ).strip()
        if not text:
            continue
        level = _HEADING_TAGS.get(node["type"])
        if level:
            headings[text_key(text)] = level
        left, top, right, bottom = objects_to_bbox(columns[0])
        position = (columns[0][0]["page_number"], top)
        blocks.append(_Block(position, left, right, bottom, text, level is not None))
    return blocks


def _references_in_tag_order(
    tagged: list[_Block],
    start: _Block,
    end: _Block | None,
    later_columns: dict[int, list[float]],
) -> list[_Block] | None:
    """Return the tagged bibliography, which can go on in a higher second column.

    ``start`` and ``end`` are lines, and ``later_columns`` tells where the columns of
    a page after the first one start. Return ``None`` when the start has
    no tag.
    """

    def order(block: _Block) -> tuple[int, int, float]:
        return _reading_position(block, later_columns)

    index = max(
        (
            i
            for i, block in enumerate(tagged)
            if block.position[0] == start.position[0]
            and is_reference_heading(block.text)
        ),
        default=None,
    )
    if index is None:
        return None
    # The tree can also hold front matter, captions and running titles after the
    # bibliography.
    heading = order(tagged[index])
    blocks = [block for block in tagged[index + 1 :] if order(block) > heading]
    # A table or figure can stand beside the references, so its caption ends them only
    # on the page where the lines end.
    end_page = end.position[0] if end else None
    stop = next(
        (
            i
            for i, block in enumerate(blocks)
            if is_back_matter_heading(block.text)
            or (block.position[0] == end_page and follows_references(block.text))
        ),
        len(blocks),
    )
    if end and (
        stop == len(blocks)
        or blocks[stop].position[0] != end_page
        or not follows_references(end.text)
    ):
        # An untagged end or a banner before the tagged heading can span columns.
        blocks = [
            block
            for block in blocks[:stop]
            if block.position < end.position or order(block) < order(end)
        ]
    return [block for block in blocks[:stop] if not follows_references(block.text)]


def _running_text(
    pages: list[Page], lines_by_page: list[list[dict[str, Any]]]
) -> set[str]:
    """Return the text at the page edges that repeats, apart from the page number."""
    pages_by_text: dict[tuple[str, ...], list[str]] = defaultdict(list)
    for page, lines in zip(pages, lines_by_page, strict=True):
        for line in lines:
            if 0.06 * page.height <= line["top"] and (
                line["bottom"] <= 0.92 * page.height
            ):
                continue
            text = line["text"]
            key = text_key(text)
            pages_by_text[key,].append(key)
            for number in re.finditer(r"\d+", text):
                # The printed number goes up with the page, so their distance stays.
                distance = str(int(number[0]) - page.page_number)
                around = (
                    text_key(text[: number.start()]),
                    text_key(text[number.end() :]),
                )
                pages_by_text[*around, distance].append(key)
    return {
        key
        for keys in pages_by_text.values()
        for key in keys
        if len(keys) > 1 or key.isdecimal()
    }


def _reference_end(lines: list[_Block]) -> _Block | None:
    """Find the first section after the bibliography in reading order."""
    for index, line in enumerate(lines[1:], 1):
        if not follows_references(line.text):
            continue
        # A journal logo and access banner can open the methods page.
        end = line
        if re.fullmatch(r"STAR[+ ]methods:?", line.text, re.IGNORECASE):
            for header in reversed(lines[1:index]):
                if header.position[0] != line.position[0] or not re.fullmatch(
                    r"ll|OPEN ACCESS(?: .+)?", header.text
                ):
                    break
                end = header
        return end
    return None


def _before_tagged_notes(
    body: list[_Block],
    blocks: list[_Block],
    headings: list[_Block],
    later_columns: dict[int, list[float]],
) -> list[_Block]:
    """Recover entries only when the tags skip every visible reference start."""
    if not body or not _REFERENCE_START.match(body[0].text):
        return []
    # A publisher note in the second column leaves the first column intact.
    notes: dict[tuple[int, int], float] = {}
    for block in blocks:
        page, column, top = _reading_position(block, later_columns)
        key = page, column
        notes[key] = min(top - _LINE_SLACK, notes.get(key, math.inf))
    # The heading of a note stands directly above it. A running header does not.
    for heading in headings:
        page, column, top = _reading_position(heading, later_columns)
        end = page, column, heading.bottom - _LINE_SLACK
        places = (_reading_position(line, later_columns) for line in body)
        following = next((place for place in places if place > end), None)
        if following and following[2] >= notes.get(following[:2], math.inf):
            key = page, column
            notes[key] = min(top - _LINE_SLACK, notes.get(key, math.inf))

    recovered = []
    for line in body:
        page, column, top = _reading_position(line, later_columns)
        if top < notes.get((page, column), math.inf):
            recovered.append(line)
        elif _REFERENCE_START.match(line.text):
            # Entry numbers can stand outside the tags of their entries.
            return []
    return recovered


def _reference_list(
    pdf: pdfplumber.PDF,
    lines_by_page: list[list[dict[str, Any]]],
    metadata: Bibliography,
    tagged: list[_Block],
) -> list[str]:
    furniture = {
        text_key(value)
        for value in (metadata.authors, metadata.publication, metadata.url)
        if value
    } | _running_text(pdf.pages, lines_by_page)
    body_by_page = [
        [line for line in lines if text_key(line["text"]) not in furniture]
        for lines in lines_by_page
    ]

    # Use the last References heading so a table-of-contents entry does not
    # start the bibliography at the beginning of the article.
    later_columns: dict[int, list[float]] = {}
    lines = _column_blocks(pdf.pages, body_by_page, later_columns)
    if not lines:
        return []
    start = lines[0]
    # The second column holds other text above a heading across both.
    across = _heads_both_columns(start, lines, later_columns)
    if across:
        lines = [line for line in lines if line.position >= start.position]
    end = _reference_end(lines)

    def is_entry(block: _Block) -> bool:
        return (
            not block.heading
            and text_key(block.text) not in furniture
            and not is_reference_heading(block.text)
        )

    def between(blocks: list[_Block]) -> list[_Block]:
        first = _reading_position(start, later_columns)
        last = _reading_position(end, later_columns) if end else (math.inf,)
        # The references are in both columns above an end across them.
        end_across = end and _heads_both_columns(end, lines, later_columns)
        return [
            block
            for block in blocks
            if first < _reading_position(block, later_columns)
            and (not across or block.position > start.position)
            and (
                _reading_position(block, later_columns) < last
                or (end_across and end and block.position < end.position)
            )
        ]

    blocks = _references_in_tag_order(tagged, start, end, later_columns)
    if blocks is None:
        blocks = between(tagged)
    headings = [block for block in blocks if block.heading]
    blocks = [block for block in blocks if is_entry(block)]
    if blocks and any(_REFERENCE_START.match(block.text) for block in blocks):
        return [_join_reference(block.text) for block in blocks]

    body = [line for line in between(lines) if is_entry(line)]
    if blocks:
        body = _before_tagged_notes(body, blocks, headings, later_columns)
        if not body:
            return [_join_reference(block.text) for block in blocks]
    return _flat_references([line.text for line in body])


def _paper(pdf: pdfplumber.PDF) -> PaperPDF:
    if not pdf.pages:
        msg = "PDF에 페이지가 없습니다."
        raise ValueError(msg)
    for page in pdf.pages:
        _read_layout(page)
    paper = PaperPDF(_cover_bibliography(pdf))
    lines_by_page = [page.extract_text_lines() for page in pdf.pages]
    previous: list[_Previous] = []
    for page, lines in zip(pdf.pages, lines_by_page, strict=True):
        found = _reading_order(
            list(_captioned_tables(page, lines, previous, paper.tables))
        )
        tables = [table for _, _, table in found]
        if found:
            paper.table_boxes[page.page_number] = [box for box, _, _ in found]
        for table in tables:
            prior = paper.tables.get(table.number)
            if prior is not None:
                paper.tables[table.number] = _extend_table(prior, table)
            else:
                paper.tables[table.number] = table
        # Only the last part of a table can continue on the next page.
        areas = {table.number: area for _, area, table in found}
        previous = [
            _Previous(area, paper.tables[number], _ended(number, area, found))
            for number, area in areas.items()
        ]
        for line in lines:
            text = line["text"]
            if (
                len(text) <= _MAX_HEADING_LENGTH
                and not table_caption(text)
                and _bold_heading(line)
            ):
                key = text_key(text)
                paper.headings[key] = 2
                if not (TABLE_NOTE.match(text) or FIGURE_CAPTION.match(text)):
                    paper.heading_lines.setdefault(page.page_number, set()).add(key)
    tagged_levels: dict[str, int] = {}
    tagged = _tagged_content(pdf, tagged_levels)
    paper.headings.update(tagged_levels)
    paper.tagged_headings = bool(tagged_levels)
    paper.references = _reference_list(pdf, lines_by_page, paper.bibliography, tagged)
    return paper


def read_paper_pdf(path: Path) -> PaperPDF:
    """Read the PDF once, without invoking an external process or network lookup.

    Raise ``OSError`` when the file cannot be opened and ``ValueError`` when its
    content cannot be read, whichever PDF library reports it.
    """
    try:
        with pdfplumber.open(path) as pdf:
            return _paper(pdf)
    except (
        PDFException,
        PSException,
        PdfminerException,
        MalformedPDFException,
    ) as exc:
        raise ValueError(str(exc)) from exc
