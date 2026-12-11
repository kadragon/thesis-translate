"""CLI entry points for exporting HWPX and extracting editable table grids."""

from __future__ import annotations

import json
import logging
import os
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING

from hwpx.errors import HwpxError
from pdfminer.pdfexceptions import PDFException, PSException
from pdfplumber.utils.exceptions import MalformedPDFException, PdfminerException

from src.core.alignment import PAGE_MARKER, find_misalignments, load_terms, read_blocks
from src.core.hwpx_export import build_hwpx, prepare_translated_tables
from src.core.paper_pdf import read_paper_pdf

if TYPE_CHECKING:
    import argparse


logger = logging.getLogger(__name__)


def _publish(path: Path, content: bytes, *, replace: bool = False) -> None:
    """Publish a full result atomically, even if two exports target the same path."""
    with NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
        scratch = Path(temporary.name)
        try:
            temporary.write(content)
            temporary.close()
            if replace:
                scratch.replace(path)
            else:
                os.link(scratch, path)
        finally:
            scratch.unlink(missing_ok=True)


def _export(args: argparse.Namespace) -> int:
    output = args.output or args.translation.with_suffix(".hwpx")
    source = read_blocks(str(args.source))
    translation = read_blocks(str(args.translation))
    problems = find_misalignments(source, translation)
    if problems or not any(not PAGE_MARKER.fullmatch(text) for text in translation):
        logger.error("번역문 구조가 올바르지 않습니다. %s", "\n".join(problems))
        return 1
    try:
        paper = read_paper_pdf(args.pdf)
        raw = json.loads(args.tables.read_text(encoding="utf-8")) if args.tables else {}
        tables, missing_translations = prepare_translated_tables(raw, paper, source)
        if missing_translations:
            logger.warning("원문 셀을 넣습니다. 표 %s", ", ".join(missing_translations))
        terms_path = args.source.with_name(
            f"{args.source.stem.removesuffix('_en')}_terms.json"
        )
        terms = load_terms([terms_path])
        document = build_hwpx(
            paper,
            list(zip(source, translation, strict=True)),
            terms,
            tables,
            args.translated_on or date.today(),
        )
        _publish(output, document, replace=args.force)
    except FileExistsError:
        logger.error("파일이 이미 있습니다. 다른 출력 경로를 지정하세요. %s", output)  # noqa: TRY400
        return 1
    except (
        OSError,
        ValueError,
        TypeError,
        HwpxError,
        PDFException,
        PSException,
        PdfminerException,
        MalformedPDFException,
    ) as exc:
        logger.error("HWPX 저장 실패. %s", exc)  # noqa: TRY400
        return 1
    logger.info("HWPX를 저장했습니다. %s", output)
    return 0


def _tables(args: argparse.Namespace) -> int:
    output = args.output or args.pdf.with_name(f"{args.pdf.stem}_tables.json")
    try:
        paper = read_paper_pdf(args.pdf)
        data = {
            number: {"caption": table.caption, "rows": table.rows, "note": table.note}
            for number, table in paper.tables.items()
        }
        _publish(
            output, (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode()
        )
    except FileExistsError:
        logger.error("파일이 이미 있습니다. 다른 출력 경로를 지정하세요. %s", output)  # noqa: TRY400
        return 1
    except (
        OSError,
        ValueError,
        PDFException,
        PSException,
        PdfminerException,
        MalformedPDFException,
    ) as exc:
        logger.error("PDF 표 추출 실패. %s", exc)  # noqa: TRY400
        return 1
    logger.info("표 %d개의 셀을 저장했습니다. %s", len(data), output)
    return 0


def add_commands(sub: argparse._SubParsersAction) -> None:
    export = sub.add_parser("hwpx", help="번역을 한글 문서로 내보내기")
    export.add_argument("pdf", type=Path)
    export.add_argument("source", type=Path)
    export.add_argument("translation", type=Path)
    export.add_argument("--tables", type=Path, help="번역한 표 셀 JSON")
    export.add_argument(
        "--translated-on",
        type=date.fromisoformat,
        metavar="YYYY-MM-DD",
        help="서지 상자에 표시할 번역일. 기본값은 실행한 날",
    )
    export.add_argument(
        "-o", "--output", type=Path, help="기본값은 번역문과 같은 이름의 .hwpx"
    )
    export.add_argument("--force", action="store_true", help="기존 파일 덮어쓰기")
    export.set_defaults(handler=_export)

    tables = sub.add_parser("hwpx-tables", help="PDF 표에서 셀·제목·주를 JSON으로 추출")
    tables.add_argument("pdf", type=Path)
    tables.add_argument(
        "-o", "--output", type=Path, help="기본값은 <PDF 이름>_tables.json"
    )
    tables.set_defaults(handler=_tables)
