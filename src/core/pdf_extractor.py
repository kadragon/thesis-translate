"""Extract paper text from a PDF into page-marked paragraph blocks."""

from __future__ import annotations

import logging
import os
import re
import stat
import statistics
import subprocess
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING

from src.core.paper_pdf import (
    FIGURE_CAPTION,
    SPACED_FIGURE,
    TABLE_NOTE,
    read_paper_pdf,
    table_caption,
    text_key,
)
from src.utils.text_file import write_text_atomic

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping

    from src.core.paper_pdf import PaperPDF

logger = logging.getLogger(__name__)

_INDENT = "  "
_SENTENCE_END = (".", "?", "!", ":", '"', "'", "”", "’", ")")  # noqa: RUF001
_PAGE_NUMBER = re.compile(r"^\d+$")
_COMPOUND = re.compile(r"[^\W_]+(?:-[^\W_]+)+")
_TRAILING_WORD = re.compile(r"(?:[^\W_]+-)+$")
_LEADING_WORD = re.compile(r"[^\W_]+(?:-[^\W_]+)*")
_XML_INVALID = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")  # pdftotext leaks these
# Layout thresholds in PDF points (1/72 in).
_INDENT_PT = 4.0  # first-line indent / hanging outdent
_JUSTIFIED_SLACK_PT = 2.0  # a "full" line ends this close to the block's right edge
_SHORT_LINE_FRACTION = 0.1  # a last line ends this far (share of width) before it
# Running headers/footers sit in these bands (share of page height from the top).
_HEADER_BAND = 0.06
_FOOTER_BAND = 0.92

Box = tuple[float, float, float, float]  # x0, top, x1, bottom in PDF points


class PDFExtractionError(RuntimeError):
    """Poppler or its layout output could not be read."""


class InsufficientTextLayerError(ValueError):
    def __init__(self, blank_pages: int, total_pages: int) -> None:
        self.blank_pages = blank_pages
        self.total_pages = total_pages
        super().__init__(f"{blank_pages}/{total_pages} pages have no text")


def _read_extraction_metadata(pdf_path: str) -> PaperPDF | None:
    path = Path(pdf_path)
    if not path.is_file():
        return None
    try:
        return read_paper_pdf(path)
    except Exception as exc:  # an optional pre-pass: any failure skips it
        logger.warning(
            "표 위치를 읽지 못해 표 셀 제거와 소제목 분리를 건너뜁니다: %s", exc
        )
        return None


def _blank_pages(pages: list[str]) -> int:
    return sum(1 for page in pages if not page.strip())


def extract_blocks(
    pdf_path: str, *, first_pdf_page: int, start_page: int, compounds: Iterable[str]
) -> list[str]:
    """Extract translation blocks from a PDF, with page-local cleanup and headings.

    Raise PDFExtractionError on a failed text read or invalid layout.
    Raise InsufficientTextLayerError if the unfiltered text is mostly blank or missing.
    Consume glossary compounds only after checking the text layer.
    """
    try:
        paper = _read_extraction_metadata(pdf_path)
        tables = paper.table_boxes if paper else {}
        pages = split_pages(
            extract_pdf_text(
                pdf_path,
                first_pdf_page=first_pdf_page,
                tables={
                    page - first_pdf_page: boxes
                    for page, boxes in tables.items()
                    if page >= first_pdf_page
                },
            )
        )
        # Cleanup can empty pages that have only tables or running heads and footers.
        layer = (
            split_pages(
                extract_pdf_text(pdf_path, first_pdf_page=first_pdf_page, clean=False)
            )
            if _blank_pages(pages) * 2 > len(pages)
            else pages
        )
    except (OSError, RuntimeError, subprocess.CalledProcessError, ET.ParseError) as exc:
        stderr = getattr(exc, "stderr", None)
        raise PDFExtractionError(stderr.strip() if stderr else str(exc)) from exc
    blank = _blank_pages(layer)
    if not layer or blank * 2 > len(layer):
        raise InsufficientTextLayerError(blank, len(layer))
    headings = paper.heading_lines if paper else {}
    return build_blocks(
        pages,
        start_page=start_page,
        compounds=compounds,
        headings={
            page - first_pdf_page: lines
            for page, lines in headings.items()
            if page >= first_pdf_page
        },
    )


def extract_pdf_text(
    pdf_path: str,
    first_pdf_page: int = 1,
    tables: Mapping[int, list[Box]] | None = None,
    *,
    clean: bool = True,
) -> str:
    """Return the PDF text with blank lines between paragraphs and form feeds
    between pages.

    Paragraphs come from pdftotext's word coordinates (``-bbox-layout``), so
    layouts that separate paragraphs only by indentation -- e.g. two-column IEEE
    papers -- still split correctly. Column order follows pdftotext's flows, which
    handles one-column, two-column and mixed pages alike.

    ``first_pdf_page`` skips leading PDF pages such as a download cover sheet.
    ``tables`` maps a 0-based extracted page to table grid boxes whose text is
    dropped (see ``layout_to_text``); ``clean=False`` keeps every line.
    """
    if not Path(pdf_path).is_file():
        msg = f"PDF file not found: {pdf_path}"
        raise FileNotFoundError(msg)
    try:
        result = subprocess.run(
            [
                "pdftotext",
                "-enc",
                "UTF-8",
                "-bbox-layout",
                *(["-f", str(first_pdf_page)] if first_pdf_page > 1 else []),
                pdf_path,
                "-",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
    except FileNotFoundError as exc:
        msg = "pdftotext not found; install poppler (e.g. `brew install poppler`)"
        raise RuntimeError(msg) from exc
    return layout_to_text(result.stdout, tables, clean=clean)


@dataclass(frozen=True)
class _Line:
    x0: float
    x1: float
    y0: float
    y1: float
    text: str


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _children(element: ET.Element, name: str) -> list[ET.Element]:
    return [child for child in element if _local(child.tag) == name]


def _parse_line(element: ET.Element) -> _Line:
    words = [word.text or "" for word in _children(element, "word")]
    return _Line(
        x0=float(element.get("xMin", 0)),
        x1=float(element.get("xMax", 0)),
        y0=float(element.get("yMin", 0)),
        y1=float(element.get("yMax", 0)),
        text=" ".join(word for word in words if word),
    )


def _ends_sentence(text: str) -> bool:
    return text.rstrip().endswith(_SENTENCE_END)


def _split_block(lines: list[_Line]) -> list[list[_Line]]:
    """Split one pdftotext block into paragraphs using line geometry."""
    counts = Counter(round(line.x0) for line in lines)
    top = max(counts.values())
    margin = min(x for x, n in counts.items() if n == top)
    right = max(line.x1 for line in lines)
    width = max(right - margin, 1.0)
    full = sum(line.x1 >= right - _JUSTIFIED_SLACK_PT for line in lines)
    justified = full * 2 >= len(lines)
    heights = [line.y1 - line.y0 for line in lines]
    gaps = [b.y0 - a.y1 for a, b in pairwise(lines)]
    gap_limit = (
        statistics.median(gaps) + statistics.median(heights) / 2 if gaps else 0.0
    )

    paragraphs: list[list[_Line]] = [[lines[0]]]
    for prev, line in pairwise(lines):
        current = paragraphs[-1]
        prev_short = prev.x1 < right - _SHORT_LINE_FRACTION * width
        prev_centered = (
            prev.x0 > margin + _INDENT_PT and prev.x1 < right - _JUSTIFIED_SLACK_PT
        )
        # Lines sharing one indent (a block quote) wrap; they start no paragraph.
        same_indent = abs(line.x0 - prev.x0) <= _INDENT_PT
        # Indent after a finished sentence or after a heading-like line.
        indented = line.x0 > margin + _INDENT_PT and (
            _ends_sentence(prev.text)
            or ((prev_short or prev_centered) and not same_indent)
        )
        hanging = line.x0 < prev.x0 - _INDENT_PT and len(current) >= 2  # noqa: PLR2004
        short_end = justified and prev_short and _ends_sentence(prev.text)
        gap = line.y0 - prev.y1 > gap_limit
        if indented or hanging or short_end or gap:
            paragraphs.append([line])
        else:
            current.append(line)
    return paragraphs


def _blocks(page: ET.Element) -> list[list[_Line]]:
    return [
        [line for line in map(_parse_line, _children(block, "line")) if line.text]
        for flow in _children(page, "flow")
        for block in _children(flow, "block")
    ]


def _at_edge(line: _Line, height: float) -> bool:
    return line.y0 < _HEADER_BAND * height or line.y1 > _FOOTER_BAND * height


def _furniture_key(text: str) -> str:
    """Letters only, so page numbers in a running header do not matter.

    Keep captions and notes: numbered labels can share the same letters.
    """
    if (
        table_caption(text)
        or FIGURE_CAPTION.match(text)
        or SPACED_FIGURE.match(text)
        or TABLE_NOTE.match(text)
    ):
        return ""
    return "".join(char for char in text.casefold() if char.isalpha())


def _in_box(line: _Line, boxes: Iterable[Box]) -> bool:
    x, y = (line.x0 + line.x1) / 2, (line.y0 + line.y1) / 2
    return any(x0 <= x <= x1 and top <= y <= bottom for x0, top, x1, bottom in boxes)


def _page_text(blocks: list[list[_Line]]) -> str:
    paragraphs: list[str] = []
    for lines in blocks:
        if lines:
            paragraphs.extend(
                "\n".join(line.text for line in group) for group in _split_block(lines)
            )
    return "\n\n".join(paragraphs)


def layout_to_text(
    xhtml: str, tables: Mapping[int, list[Box]] | None = None, *, clean: bool = True
) -> str:
    """Convert ``pdftotext -bbox-layout`` output into blank-line paragraphs.

    Pages are separated (and terminated) by form feeds, matching plain pdftotext.
    Dropped before paragraphs form: lines at the top or bottom edge whose letters
    repeat at an edge of at least a third of the pages (two at least; running
    title, DOI footer), even inside a body block, and lines inside ``tables``
    (0-based page index -> grid boxes).
    """
    if not xhtml.strip():
        return ""
    root = ET.fromstring(_XML_INVALID.sub("", xhtml))  # local pdftotext output
    pages = [element for element in root.iter() if _local(element.tag) == "page"]
    heights = [float(page.get("height", 0)) for page in pages]
    blocks = [_blocks(page) for page in pages]
    edge_pages = Counter(
        key
        for page_blocks, height in zip(blocks, heights, strict=True)
        for key in {
            _furniture_key(line.text)
            for lines in page_blocks
            for line in lines
            if _at_edge(line, height)
        }
        if key
    )
    # Running headers alternate between odd and even pages; a short closing line
    # ("students.") that happens to sit at the edge of two pages is not furniture.
    least = max(2, -(-len(pages) // 3))
    furniture = {key for key, count in edge_pages.items() if count >= least}
    tables = tables or {}

    def keep(line: _Line, index: int) -> bool:
        if not clean:
            return True
        if _at_edge(line, heights[index]) and _furniture_key(line.text) in furniture:
            return False
        return not _in_box(line, tables.get(index, ()))

    return "".join(
        _page_text([[line for line in lines if keep(line, i)] for lines in page]) + "\f"
        for i, page in enumerate(blocks)
    )


def split_pages(raw: str) -> list[str]:
    """Split pdftotext output into pages, dropping the trailing empty page."""
    pages = raw.split("\f")
    if pages and not pages[-1].strip():
        pages.pop()
    return pages


def _known_compounds(pages: list[str], extra: Iterable[str]) -> frozenset[str]:
    """Casefolded hyphenated words written whole on one line, plus ``extra``."""
    lines = [line for page in pages for line in page.split("\n")]
    return frozenset(
        match.casefold()
        for line in [*lines, *extra]
        for match in _COMPOUND.findall(line)
    )


def _is_known_compound(head: str, tail: str, compounds: frozenset[str]) -> bool:
    """Whether some ``...head-`` + ``tail...`` word span forms a known compound."""
    left = head.casefold().rstrip("-").split("-")
    right = tail.casefold().split("-")
    return any(
        "-".join(left[i:] + right[:j]) in compounds
        for i in range(len(left))
        for j in range(1, len(right) + 1)
    )


def _join(left: str, right: str, compounds: frozenset[str] = frozenset()) -> str:
    if left.endswith("-") and left[-2:-1].isalnum():
        # Lowercase continuation is a line-break hyphen unless the hyphenated
        # compound is known; otherwise keep it.
        if not right[:1].islower():
            return left + right
        head, tail = _TRAILING_WORD.search(left), _LEADING_WORD.match(right)
        if head and tail and _is_known_compound(head.group(), tail.group(), compounds):
            return left + right
        return left[:-1] + right
    return f"{left} {right}"


@dataclass(frozen=True)
class _Paragraph:
    text: str
    heading: bool = False


def _paragraphs(
    page: str, compounds: frozenset[str], headings: Collection[str]
) -> list[_Paragraph]:
    paragraphs: list[_Paragraph] = []
    current = ""
    current_is_heading = False
    for raw_line in [*page.split("\n"), ""]:
        line = raw_line.strip()
        heading = bool(headings) and text_key(line) in headings
        if current and (not line or heading != current_is_heading):
            if not _PAGE_NUMBER.fullmatch(current):
                paragraph = _Paragraph(current, current_is_heading)
                if paragraphs and _is_continuation(paragraphs[-1], paragraph):
                    merged = _join(paragraphs[-1].text, current, compounds)
                    paragraphs[-1] = _Paragraph(merged)
                else:
                    paragraphs.append(paragraph)
            current = ""
        if line:
            current = _join(current, line, compounds) if current else line
            current_is_heading = heading
    return paragraphs


def _is_continuation(previous: _Paragraph, following: _Paragraph) -> bool:
    return (
        not (previous.heading or following.heading)
        and not _ends_sentence(previous.text)
        and following.text[:1].islower()
    )


def build_blocks(
    pages: list[str],
    start_page: int,
    compounds: Iterable[str] = (),
    *,
    headings: Mapping[int, Collection[str]] | None = None,
) -> list[str]:
    """Build blocks: a ``p.N`` marker before each page, then its paragraphs.

    A paragraph cut off by a column or page break (no closing punctuation, next
    part starting in lowercase) is joined; across pages it moves to the later page.
    A line-end hyphen is kept when the hyphenated word appears whole elsewhere in
    ``pages`` or in ``compounds`` (e.g. glossary terms).
    ``headings`` maps a 0-based extracted page to normalized bold-line texts.
    A change between heading and body lines ends the block, even without a blank line.
    """
    known = _known_compounds(pages, compounds)
    headings = headings or {}
    page_paragraphs = [
        _paragraphs(page, known, headings.get(i, ())) for i, page in enumerate(pages)
    ]
    for current, following in pairwise(page_paragraphs):
        if current and following and _is_continuation(current[-1], following[0]):
            following[0] = _Paragraph(
                _join(current.pop().text, following[0].text, known)
            )

    blocks: list[str] = []
    for offset, paragraphs in enumerate(page_paragraphs):
        blocks.append(f"p.{start_page + offset}")
        blocks.extend(paragraph.text for paragraph in paragraphs)
    return blocks


def write_blocks(blocks: list[str], output_path: str, *, force: bool = False) -> None:
    """Write indented blocks, refusing to replace an existing file unless forced."""
    text = "".join(f"{_INDENT}{block}\n\n" for block in blocks)
    output = Path(output_path)
    if force and output.is_fifo():
        # /dev/stdout can point to a pipe with no resolvable filesystem path.
        # Open without creating or truncating, then check the actual descriptor.
        with os.fdopen(os.open(output, os.O_WRONLY), "w", encoding="utf-8") as pipe:
            if not stat.S_ISFIFO(os.fstat(pipe.fileno()).st_mode):
                raise PermissionError(output)
            pipe.write(text)
        return
    write_text_atomic(output, text, replace=force)
