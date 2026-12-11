"""CLI for preparing papers for Claude translation and checking the result."""

from __future__ import annotations

import argparse
import logging
import os
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING
from xml.etree.ElementTree import ParseError

from src.core.alignment import (
    find_figure_ref_mismatches,
    find_length_outliers,
    find_misalignments,
    find_number_mismatches,
    find_term_shadows,
    find_term_violations,
    find_untranslated,
    interleave,
    load_terms,
    read_blocks,
)
from src.core.paper_pdf import read_paper_pdf
from src.core.pdf_extractor import (
    build_blocks,
    extract_pdf_text,
    split_pages,
    write_blocks,
)
from src.core.polish import remove_connective_commas
from src.hwpx_cli import add_commands
from src.utils.output_formatter import OutputFormatter
from src.utils.rich_logging import configure_logging

if TYPE_CHECKING:
    from src.core.alignment import TermEntry
    from src.core.paper_pdf import PaperPDF

logger = logging.getLogger(__name__)

_INDENT = "  "
# The shared glossary lives at the repo root, wherever the CLI is run from.
PROJECT_ROOT = Path(__file__).resolve().parent.parent
# Set by the bot for isolated jobs: their snapshot, not the live shared file.
GLOSSARY_ENV = "THESIS_TRANSLATE_GLOSSARY"


def _glossary() -> Path:
    override = os.environ.get(GLOSSARY_ENV)
    return Path(override) if override else PROJECT_ROOT / "glossary.json"


def _sibling(source: str, suffix: str) -> Path:
    """``paper_en.txt`` or ``paper_ko.txt`` -> ``paper<suffix>`` next to it."""
    path = Path(source)
    stem = next(
        (
            path.name.removesuffix(end)
            for end in ("_en.txt", "_ko.txt")
            if path.name.endswith(end)
        ),
        path.stem,
    )
    return path.with_name(f"{stem}{suffix}")


def _compounds() -> list[str]:
    """Glossary terms for hyphen repair; extraction never fails on the glossary."""
    try:
        return [entry["term"] for entry in load_terms([_glossary()])]
    except ValueError as exc:
        logger.warning("용어 파일 오류(하이픈 복원에 쓰지 않음): %s", exc)
        return []


def _read_paper(pdf: str) -> PaperPDF | None:
    """Read optional table grids and heading lines for text extraction."""
    if not Path(pdf).is_file():
        return None
    try:
        return read_paper_pdf(Path(pdf))
    except Exception as exc:  # an optional pre-pass: any failure skips it
        logger.warning(
            "표 위치를 읽지 못해 표 셀 제거와 소제목 분리를 건너뜁니다: %s", exc
        )
        return None


def _blank_pages(pages: list[str]) -> int:
    return sum(1 for page in pages if not page.strip())


def _extract(args: argparse.Namespace) -> int:
    output = args.output or f"{Path(args.pdf).stem}_en.txt"
    if Path(output).exists() and not args.force:
        logger.error("%s 파일이 이미 있습니다. 덮어쓰려면 --force를 쓰세요.", output)
        return 1

    first = args.first_pdf_page
    try:
        paper = _read_paper(args.pdf)
        tables = paper.table_boxes if paper else {}
        pages = split_pages(
            extract_pdf_text(
                args.pdf,
                first_pdf_page=first,
                tables={
                    page - first: boxes
                    for page, boxes in tables.items()
                    if page >= first
                },
            )
        )
        # Cleanup can empty a text page (only a table or furniture on it), so a
        # scan is judged from the unfiltered text layer.
        layer = (
            split_pages(extract_pdf_text(args.pdf, first_pdf_page=first, clean=False))
            if _blank_pages(pages) * 2 > len(pages)
            else pages
        )
    except (
        FileNotFoundError,
        RuntimeError,
        OSError,
        subprocess.CalledProcessError,
        ParseError,
    ) as exc:
        # pdftotext's own message (encrypted, broken xref) says more than its exit code.
        stderr = getattr(exc, "stderr", None)
        logger.error("PDF 추출 실패: %s", stderr.strip() if stderr else exc)  # noqa: TRY400
        return 1
    blank = _blank_pages(layer)
    if not layer or blank * 2 > len(layer):
        logger.error(
            "텍스트가 없는 쪽이 %d/%d쪽입니다. 스캔본으로 보이며 OCR이 필요합니다.",
            blank,
            len(layer),
        )
        return 1
    headings = paper.heading_lines if paper else {}
    blocks = build_blocks(
        pages,
        start_page=args.start_page,
        compounds=_compounds(),
        headings={
            page - first: lines for page, lines in headings.items() if page >= first
        },
    )
    write_blocks(blocks, output)
    logger.info("%d개 블록을 %s에 저장했습니다.", len(blocks), output)
    return 0


def _verify(args: argparse.Namespace) -> int:
    source = read_blocks(args.source)
    translation = read_blocks(args.translation)
    problems = find_misalignments(source, translation)
    for problem in problems:
        logger.error(problem)
    for block in find_untranslated(translation):
        logger.warning("한글 없음: %s", block)
    if problems:
        return 1
    term_paths = (
        [Path(path) for path in args.glossary]
        if args.glossary
        else [_glossary(), _sibling(args.source, "_terms.json")]
    )
    try:
        terms = load_terms(term_paths)
    except ValueError as exc:
        logger.error("용어 파일 오류: %s", exc)  # noqa: TRY400
        return 1
    for outlier in find_length_outliers(source, translation):
        logger.warning("길이 이상(누락 의심): %s", outlier)
    for mismatch in find_number_mismatches(source, translation):
        logger.warning("숫자 불일치: %s", mismatch)
    for mismatch in find_figure_ref_mismatches(source, translation):
        logger.warning("그림·표 참조: %s", mismatch)
    for violation in find_term_violations(source, translation, terms):
        logger.warning("용어 불일치: %s", violation)
    logger.info("원문과 번역문의 문단·페이지 구조가 일치합니다.")
    return 0


def _entry(entry: TermEntry) -> str:
    return (
        f"{entry['term']} → {entry['translation']} ({entry['file']} #{entry['index']})"
    )


def _terms_check(args: argparse.Namespace) -> int:
    # No files: verify's default list; a missing default is skipped, as there.
    named = bool(args.files)
    if args.source and not Path(args.source).is_file():
        logger.error("원문 파일 없음: %s", args.source)
        return 1
    candidates = (
        [Path(path) for path in args.files]
        if named
        else [_glossary()]
        + ([_sibling(args.source, "_terms.json")] if args.source else [])
    )
    paths: list[Path] = []
    seen: set[Path] = set()
    for path in candidates:
        if not path.is_file():
            if not named:
                logger.info("용어 파일 없음(건너뜀): %s", path)
                continue
            logger.error("용어 파일 없음: %s", path)
            return 1
        if path.resolve() in seen:
            logger.warning("같은 파일을 다시 지정해 건너뜀: %s", path)
            continue
        seen.add(path.resolve())
        paths.append(path)
    if not paths:
        logger.warning("검사할 용어 파일이 없습니다.")
    try:
        shadows = find_term_shadows(paths)
    except (ValueError, OSError) as exc:
        logger.error("용어 파일 오류: %s", exc)  # noqa: TRY400
        return 1
    conflicts = [s for s in shadows if s["kind"] == "conflict"]
    for shadow in shadows:
        if shadow["kind"] == "conflict":
            logger.warning(
                "용어 충돌: %s 채택, %s 가려짐",
                _entry(shadow["kept"]),
                _entry(shadow["shadowed"]),
            )
        else:
            logger.info("같은 번역어 중복: %s", _entry(shadow["shadowed"]))
    logger.info(
        "충돌 %d건, 같은 번역어 중복 %d건",
        len(conflicts),
        len(shadows) - len(conflicts),
    )
    return 1 if conflicts else 0


def _dual(args: argparse.Namespace) -> int:
    source = read_blocks(args.source)
    translation = read_blocks(args.translation)
    problems = find_misalignments(source, translation)
    if problems:
        for problem in problems:
            logger.error(problem)
        return 1
    output = Path(args.output) if args.output else _sibling(args.source, "_dual.txt")
    output.write_text(
        "".join(
            "".join(f"{_INDENT}{line}\n" for line in group) + "\n"
            for group in interleave(source, translation)
        ),
        encoding="utf-8",
    )
    logger.info("원문 병기본을 %s에 저장했습니다.", output)
    return 0


def _polish(args: argparse.Namespace) -> int:
    if not args.commas:
        logger.error("적용할 정리 규칙을 고르세요(예: --commas).")
        return 1
    try:
        terms = load_terms([_glossary(), _sibling(args.file, "_terms.json")])
    except ValueError as exc:
        logger.error("용어 파일 오류: %s", exc)  # noqa: TRY400
        return 1
    path = Path(args.file)
    text, count = remove_connective_commas(
        path.read_text(encoding="utf-8"), [entry["translation"] for entry in terms]
    )
    path.write_text(text, encoding="utf-8")
    logger.info("연결어미 뒤 쉼표 %d개를 지웠습니다: %s", count, path)
    return 0


def _format(args: argparse.Namespace) -> int:
    OutputFormatter.format_output(args.file)
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="thesis-translate")
    sub = parser.add_subparsers(dest="command", required=True)

    extract = sub.add_parser("extract", help="PDF를 문단 블록 입력 파일로 추출")
    extract.add_argument("pdf")
    extract.add_argument(
        "--start-page", type=int, default=1, help="첫 페이지의 인쇄된 쪽 번호"
    )
    extract.add_argument(
        "--first-pdf-page",
        type=int,
        default=1,
        help="추출을 시작할 PDF 쪽(표지 건너뛰기)",
    )
    extract.add_argument("-o", "--output", help="기본값: <PDF 이름>_en.txt")
    extract.add_argument("--force", action="store_true", help="기존 파일 덮어쓰기")
    extract.set_defaults(handler=_extract)

    verify = sub.add_parser("verify", help="원문·번역문 구조 일치 확인")
    verify.add_argument("source")
    verify.add_argument("translation")
    verify.add_argument(
        "--glossary",
        action="append",
        help="용어 파일(반복 가능). 기본값: glossary.json, <PDF 이름>_terms.json",
    )
    verify.set_defaults(handler=_verify)

    terms_check = sub.add_parser(
        "terms-check", help="용어 파일 사이에서 가려지는 번역어 확인"
    )
    terms_files = terms_check.add_mutually_exclusive_group()
    terms_files.add_argument(
        "files",
        nargs="*",
        default=[],
        help="우선순위 순서의 용어 파일(앞쪽이 채택됨). 기본값: glossary.json",
    )
    terms_files.add_argument(
        "--source",
        help="원문 파일. verify처럼 glossary.json, <PDF 이름>_terms.json 검사",
    )
    terms_check.set_defaults(handler=_terms_check)

    dual = sub.add_parser("dual", help="원문·번역문 병기본 만들기")
    dual.add_argument("source")
    dual.add_argument("translation")
    dual.add_argument("-o", "--output", help="기본값: <PDF 이름>_dual.txt")
    dual.set_defaults(handler=_dual)

    fmt = sub.add_parser("format", help="번역 파일 들여쓰기 정리")
    fmt.add_argument("file")
    fmt.set_defaults(handler=_format)

    polish = sub.add_parser("polish", help="번역문의 기계적 번역투 정리(선택한 규칙만)")
    polish.add_argument("file")
    polish.add_argument(
        "--commas", action="store_true", help="연결어미 뒤 쉼표 삭제(하며, → 하며)"
    )
    polish.set_defaults(handler=_polish)
    add_commands(sub)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the CLI and return the process exit code."""
    configure_logging()
    args = _parser().parse_args(argv)
    try:
        code: int = args.handler(args)
    except FileNotFoundError as exc:
        logger.error("파일을 찾을 수 없습니다: %s", exc.filename or exc)  # noqa: TRY400
        return 1
    return code


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
