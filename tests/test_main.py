"""Tests for the thesis-translate CLI."""

import errno
import logging
import os
import subprocess
import sys
from unittest.mock import patch
from xml.etree.ElementTree import ParseError

import pytest

from src.core.paper_pdf import Bibliography, PaperPDF, text_key
from src.main import main
from src.utils.rich_logging import configure_logging, get_console


def test_extract_names_input_after_pdf(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    with patch(
        "src.core.pdf_extractor.extract_pdf_text", return_value="Body.\fMore."
    ) as ext:
        code = main(["extract", "/papers/Lacy 2022.pdf", "--start-page", "10"])

    assert code == 0
    ext.assert_called_once_with("/papers/Lacy 2022.pdf", first_pdf_page=1, tables={})
    assert (tmp_path / "Lacy 2022_en.txt").read_text(encoding="utf-8") == (
        "  p.10\n\n  Body.\n\n  p.11\n\n  More.\n\n"
    )


def test_extract_passes_first_pdf_page(tmp_path):
    out = tmp_path / "in.txt"

    with patch("src.core.pdf_extractor.extract_pdf_text", return_value="Body.") as ext:
        main(["extract", "paper.pdf", "--first-pdf-page", "2", "-o", str(out)])

    ext.assert_called_once_with("paper.pdf", first_pdf_page=2, tables={})


def test_extract_maps_table_and_heading_hints_after_skipping_a_pdf_cover(tmp_path):
    pdf = tmp_path / "chapter.pdf"
    pdf.touch()
    out = tmp_path / "in.txt"
    heading = "Learning by doing"
    lead = "The chapter opens with an example."
    cover_box = (0.0, 0.0, 50.0, 50.0)
    table_box = (100.0, 100.0, 200.0, 200.0)
    paper = PaperPDF(
        Bibliography("Example handbook"),
        table_boxes={1: [cover_box], 2: [table_box]},
        heading_lines={2: {text_key(heading)}},
    )

    with (
        patch("src.core.pdf_extractor.read_paper_pdf", return_value=paper),
        patch(
            "src.core.pdf_extractor.extract_pdf_text",
            return_value=f"{heading}\n{lead}\f",
        ) as ext,
    ):
        assert (
            main(
                [
                    "extract",
                    str(pdf),
                    "--first-pdf-page",
                    "2",
                    "--start-page",
                    "12",
                    "-o",
                    str(out),
                ]
            )
            == 0
        )

    ext.assert_called_once_with(str(pdf), first_pdf_page=2, tables={0: [table_box]})
    assert out.read_text(encoding="utf-8") == f"  p.12\n\n  {heading}\n\n  {lead}\n\n"


def test_extract_refuses_to_overwrite_existing_input(tmp_path):
    out = tmp_path / "in.txt"
    out.write_text("cleaned by hand", encoding="utf-8")

    with patch("src.core.pdf_extractor.extract_pdf_text", return_value="Body."):
        code = main(["extract", "paper.pdf", "-o", str(out)])

    assert code == 1
    assert out.read_text(encoding="utf-8") == "cleaned by hand"


def test_extract_preserves_file_created_during_extraction(tmp_path, caplog):
    out = tmp_path / "paper_en.txt"

    def read_pdf(*_args, **_kwargs):
        out.write_text("cleaned by hand", encoding="utf-8")
        return "Body."

    with (
        patch("src.main.configure_logging"),
        patch("src.core.pdf_extractor.extract_pdf_text", side_effect=read_pdf),
    ):
        code = main(["extract", "paper.pdf", "-o", str(out)])

    assert code == 1
    assert out.read_text(encoding="utf-8") == "cleaned by hand"
    assert "--force" in caplog.text


@pytest.mark.parametrize("concurrent", [False, True])
def test_extract_without_hard_links(tmp_path, concurrent):
    out = tmp_path / "new.txt"

    def unsupported(_scratch, target):
        if concurrent:
            target.write_text("hand edited", encoding="utf-8")
        raise PermissionError(errno.EPERM, "no hard links")

    with (
        patch("src.core.pdf_extractor.extract_pdf_text", return_value="Example"),
        patch("os.link", side_effect=unsupported),
    ):
        code = main(["extract", "paper.pdf", "-o", str(out)])

    assert code == int(concurrent)
    expected = "hand edited" if concurrent else "  p.1\n\n  Example\n\n"
    assert out.read_text(encoding="utf-8") == expected


def test_extract_without_hard_links_cleans_up_failed_write(tmp_path):
    out = tmp_path / "new.txt"
    _expect_short_write(["extract", "paper.pdf", "-o", str(out)], hard_links=False)
    assert not list(tmp_path.iterdir())


def test_extract_reports_destination_when_hard_links_denied(tmp_path, caplog):
    out = tmp_path / "new.txt"
    denied = PermissionError(errno.EACCES, "denied", "scratch")
    with (
        patch("src.main.configure_logging"),
        patch("src.main.extract_blocks", return_value=["p.1", "Example"]),
        patch("os.link", side_effect=denied),
    ):
        assert main(["extract", "paper.pdf", "-o", str(out)]) == 1
    assert str(out) in caplog.text
    assert not out.exists()


@pytest.mark.skipif(sys.platform != "linux", reason="requires Linux /dev/stdout")
def test_forced_extract_to_stdout_pipe():
    script = """
from unittest.mock import patch
from src.main import main

with patch("src.main.extract_blocks", return_value=["p.1", "Example"]):
    raise SystemExit(main(["extract", "paper.pdf", "--force", "-o", "/dev/stdout"]))
"""
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, check=False, timeout=10
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == b"  p.1\n\n  Example\n\n"


@pytest.mark.skipif(sys.platform != "linux", reason="requires Linux /dev/stdout")
@pytest.mark.parametrize("count", [1, 5000])
def test_extract_reports_closed_pipe_reader(count):
    # The short text fails on close, the long one while it is written.
    script = f"""
from unittest.mock import patch
from src.main import main

with patch("src.main.extract_blocks", return_value=["Example"] * {count}):
    raise SystemExit(main(["extract", "paper.pdf", "--force", "-o", "/dev/stdout"]))
"""
    reader, writer = os.pipe()
    os.close(reader)
    try:
        result = subprocess.run(
            [sys.executable, "-c", script],
            stdout=writer,
            stderr=subprocess.PIPE,
            check=False,
            timeout=10,
            encoding="utf-8",
        )
    finally:
        os.close(writer)

    assert result.returncode == 1
    assert result.stderr == (
        "읽는 쪽이 파이프를 먼저 닫아 출력을 끝내지 못했습니다: /dev/stdout\n"
    )


def test_extract_overwrites_with_force(tmp_path):
    out = tmp_path / "in.txt"
    out.write_text("old", encoding="utf-8")

    with patch("src.core.pdf_extractor.extract_pdf_text", return_value="Body."):
        code = main(["extract", "paper.pdf", "-o", str(out), "--force"])

    assert code == 0
    assert out.read_text(encoding="utf-8") == "  p.1\n\n  Body.\n\n"


@pytest.mark.parametrize("force", [False, True])
def test_extract_leaves_no_partial_output_on_short_write(tmp_path, force):
    out = tmp_path / "paper_en.txt"
    command = ["extract", "paper.pdf", "-o", str(out)]
    if force:
        out.write_text("cleaned by hand", encoding="utf-8")
        command.append("--force")

    _expect_short_write(command)

    if force:
        assert out.read_text(encoding="utf-8") == "cleaned by hand"
    else:
        assert not out.exists()

    body = "Results. " * 80
    with patch("src.core.pdf_extractor.extract_pdf_text", return_value=body):
        assert main(command) == 0
    assert out.read_text(encoding="utf-8") == f"  p.1\n\n  {body.strip()}\n\n"


def test_extract_returns_error_when_extraction_fails(tmp_path):
    out = tmp_path / "in.txt"
    with patch(
        "src.core.pdf_extractor.extract_pdf_text",
        side_effect=RuntimeError("no poppler"),
    ):
        assert main(["extract", "paper.pdf", "-o", str(out)]) == 1


def test_verify_passes_for_aligned_files(tmp_path):
    src = tmp_path / "src.txt"
    dst = tmp_path / "dst.txt"
    src.write_text("  p.1\n\n  A.\n\n", encoding="utf-8")
    dst.write_text("  p.1\n\n  가.\n\n", encoding="utf-8")

    assert main(["verify", str(src), str(dst)]) == 0


@pytest.mark.parametrize("text", ["", "  p.1\n\n  p.2\n\n"])
def test_verify_rejects_translation_without_paragraphs(tmp_path, caplog, text):
    src = _write(tmp_path / "paper_en.txt", text)
    dst = _write(tmp_path / "paper_ko.txt", text)

    with patch("src.main.configure_logging"):
        assert main(["verify", src, dst]) == 1
    assert "번역문에 문단이 없습니다" in caplog.text


def test_verify_allows_empty_pages_with_content_elsewhere(tmp_path):
    src = _write(tmp_path / "paper_en.txt", "p.1\np.2\nBody.\np.3\n")
    dst = _write(tmp_path / "paper_ko.txt", "p.1\np.2\n본문.\np.3\n")

    assert main(["verify", src, dst]) == 0


def test_verify_fails_for_misaligned_files(tmp_path):
    src = tmp_path / "src.txt"
    dst = tmp_path / "dst.txt"
    src.write_text("  p.1\n\n  A.\n\n  B.\n\n", encoding="utf-8")
    dst.write_text("  p.1\n\n  가.\n\n", encoding="utf-8")

    assert main(["verify", str(src), str(dst)]) == 1


@pytest.mark.parametrize(
    "translation",
    ["p.2\n가.\np.1\n나.", "p.1\n가.\n나.\np.2"],
    ids=["reordered-pages", "paragraph-on-wrong-page"],
)
def test_verify_rejects_misalignment_with_matching_totals(tmp_path, translation):
    src = tmp_path / "paper_en.txt"
    dst = tmp_path / "paper_ko.txt"
    src.write_text("p.1\nA.\np.2\nB.", encoding="utf-8")
    dst.write_text(translation, encoding="utf-8")

    assert main(["verify", str(src), str(dst)]) == 1


def test_verify_warns_but_passes_on_untranslated_paragraph(tmp_path, caplog):
    src = tmp_path / "src.txt"
    dst = tmp_path / "dst.txt"
    src.write_text("  p.1\n\n  A.\n\n", encoding="utf-8")
    dst.write_text("  p.1\n\n  Still English.\n\n", encoding="utf-8")

    with patch("src.main.configure_logging"):
        assert main(["verify", str(src), str(dst)]) == 0
    assert "Still English." in caplog.text


def test_verify_warns_but_passes_on_short_translation(tmp_path, caplog):
    src = tmp_path / "src.txt"
    dst = tmp_path / "dst.txt"
    body = "Long sentence here. " * 20
    src.write_text(f"  p.1\n\n  {body}\n\n", encoding="utf-8")
    dst.write_text("  p.1\n\n  짧다.\n\n", encoding="utf-8")

    with patch("src.main.configure_logging"):
        assert main(["verify", str(src), str(dst)]) == 0
    assert "길이 이상" in caplog.text


def test_extract_refuses_pdf_without_text_layer(tmp_path):
    out = tmp_path / "in.txt"

    with patch("src.core.pdf_extractor.extract_pdf_text", return_value="\f \fBody.\f"):
        code = main(["extract", "scan.pdf", "-o", str(out)])

    assert code == 1
    assert not out.exists()


def _write(path, text):
    path.write_text(text, encoding="utf-8")
    return str(path)


def test_verify_warns_on_swapped_compound_references(tmp_path, caplog):
    src = _write(
        tmp_path / "paper_en.txt", "p.1\nTable 3.1 and Figure 3.2 show the results."
    )
    dst = _write(
        tmp_path / "paper_ko.txt", "p.1\n표 3.2와 그림 3.1은 결과를 보여 준다."
    )

    with patch("src.main.configure_logging"):
        assert main(["verify", src, dst]) == 0
    assert "표 3.1 없음" in caplog.text
    assert "그림 3.2 없음" in caplog.text
    assert "숫자 불일치" not in caplog.text


def test_verify_warns_on_number_figure_and_term_problems(tmp_path, caplog):
    src = _write(
        tmp_path / "paper_en.txt",
        "  p.1\n\n  Machine unlearning on 50 tasks (Figure 2).\n\n",
    )
    dst = _write(tmp_path / "paper_ko.txt", "  p.1\n\n  기계 망각을 40개 과제에서.\n\n")
    _write(
        tmp_path / "paper_terms.json",
        '[{"term": "unlearning", "translation": "언러닝"}]',
    )

    with patch("src.main.configure_logging"):
        assert main(["verify", src, dst]) == 0
    assert "숫자 불일치" in caplog.text
    assert "그림 2 없음" in caplog.text
    assert "unlearning → 언러닝 없음" in caplog.text


@pytest.mark.parametrize(
    ("translated", "exit_code", "warnings"),
    [
        (
            "p.3\n5% 올랐다.\n",
            0,
            ["백분율 단위 불일치: p.3 #1: 5 percentage points → 5%"],
        ),
        (
            "p.3\n5퍼센트 올랐다.\n",
            0,
            ["백분율 단위 불일치: p.3 #1: 5 percentage points → 5퍼센트"],
        ),
        ("p.3\n5%p 올랐다.\n", 0, []),
        ("p.3\n5% 올랐다.\n문단 추가.\n", 1, []),
        ("p.4\n5% 올랐다.\n", 1, []),
    ],
)
def test_verify_percent_unit_warning(tmp_path, capsys, translated, exit_code, warnings):
    src = _write(tmp_path / "paper_en.txt", "p.3\nRose 5 percentage points.\n")
    dst = _write(tmp_path / "paper_ko.txt", translated)

    assert main(["verify", src, dst]) == exit_code
    assert capsys.readouterr().err.splitlines() == warnings


def test_verify_uses_explicit_glossary_option(tmp_path, caplog):
    src = _write(tmp_path / "s.txt", "  p.1\n\n  A transformer.\n\n")
    dst = _write(tmp_path / "d.txt", "  p.1\n\n  변환기.\n\n")
    gloss = _write(
        tmp_path / "g.json", '[{"term": "transformer", "translation": "트랜스포머"}]'
    )

    with patch("src.main.configure_logging"):
        assert main(["verify", src, dst, "--glossary", gloss]) == 0
    assert "transformer → 트랜스포머 없음" in caplog.text


def test_verify_fails_on_malformed_terms_file(tmp_path):
    src = _write(tmp_path / "s.txt", "  p.1\n\n  A.\n\n")
    dst = _write(tmp_path / "d.txt", "  p.1\n\n  가.\n\n")
    gloss = _write(tmp_path / "g.json", '{"not": "a list"}')

    assert main(["verify", src, dst, "--glossary", gloss]) == 1


def test_dual_writes_interleaved_file_named_after_source(tmp_path):
    src = _write(tmp_path / "paper_en.txt", "  p.1\n\n  A.\n\n  B.\n\n")
    dst = _write(tmp_path / "paper_ko.txt", "  p.1\n\n  가.\n\n  나.\n\n")

    assert main(["dual", src, dst]) == 0
    assert (tmp_path / "paper_dual.txt").read_text(encoding="utf-8") == (
        "  p.1\n\n  A.\n  가.\n\n  B.\n  나.\n\n"
    )


def test_dual_refuses_misaligned_files(tmp_path):
    src = _write(tmp_path / "paper_en.txt", "  p.1\n\n  A.\n\n  B.\n\n")
    dst = _write(tmp_path / "paper_ko.txt", "  p.1\n\n  가.\n\n")

    assert main(["dual", src, dst]) == 1
    assert not (tmp_path / "paper_dual.txt").exists()


def test_format_indents_output_file(tmp_path):
    dst = tmp_path / "dst.txt"
    dst.write_text("p.1\n\n가.\n", encoding="utf-8")

    assert main(["format", str(dst)]) == 0
    assert dst.read_text(encoding="utf-8") == "  p.1\n\n  가.\n"


@pytest.mark.parametrize(
    "command",
    [["format"], ["polish", "--commas"], ["extract", "paper.pdf", "--force", "-o"]],
)
def test_write_requires_writable_directory(tmp_path, caplog, command):
    dst = tmp_path / "paper.txt"
    original = "보고하고, 검토한다.\n"
    dst.write_text(original, encoding="utf-8")
    mode = tmp_path.stat().st_mode
    try:
        tmp_path.chmod(0o555)
        if os.access(tmp_path, os.W_OK):
            pytest.skip("requires directory permissions to be enforced")
        with (
            patch("src.main.configure_logging"),
            patch("src.core.pdf_extractor.extract_pdf_text", return_value="Results."),
        ):
            assert main([*command, str(dst)]) == 1
    finally:
        tmp_path.chmod(mode)

    assert "권한" in caplog.text
    assert dst.read_text(encoding="utf-8") == original


def _expect_short_write(command, *, hard_links=True):
    # Only the child has a file size limit. Buffered output fails on flush.
    script = """
import errno
import os
import resource
import sys
from unittest.mock import patch
from src.main import main

def limit_size():
    resource.setrlimit(resource.RLIMIT_FSIZE, (128, 128))

if sys.argv.pop(1) == "False":
    # Let staging succeed, then fail the exclusive write on flush.
    def unsupported(*args):
        limit_size()
        raise PermissionError(errno.EPERM, "no hard links")
    os.link = unsupported
else:
    limit_size()
try:
    body = "Results. " * 80
    with patch("src.core.pdf_extractor.extract_pdf_text", return_value=body):
        main(sys.argv[1:])
except OSError as exc:
    sys.exit(exc.errno != errno.EFBIG)
sys.exit(1)
"""
    result = subprocess.run(
        [sys.executable, "-B", "-c", script, str(hard_links), *command],
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    ("command", "expected_line"),
    [
        (["format"], "  번역하고, 검토합니다.\n"),
        (["polish", "--commas"], "번역하고 검토합니다.\n"),
    ],
)
def test_preserves_translation_on_short_write(tmp_path, command, expected_line):
    dst = tmp_path / "paper_ko.txt"
    original = "번역하고, 검토합니다.\n" * 100
    dst.write_text(original, encoding="utf-8")
    _expect_short_write([*command, str(dst)])
    assert dst.read_text(encoding="utf-8") == original
    assert list(tmp_path.iterdir()) == [dst]

    assert main([*command, str(dst)]) == 0
    assert dst.read_text(encoding="utf-8") == expected_line * 100


def test_extract_reports_pdftotext_failure_without_traceback(tmp_path):
    out = tmp_path / "in.txt"
    error = subprocess.CalledProcessError(1, ["pdftotext"])
    with patch("src.core.pdf_extractor.extract_pdf_text", side_effect=error):
        assert main(["extract", "paper.pdf", "-o", str(out)]) == 1


def test_extract_reports_malformed_layout_without_traceback(tmp_path):
    out = tmp_path / "in.txt"
    with patch(
        "src.core.pdf_extractor.extract_pdf_text", side_effect=ParseError("bad")
    ):
        assert main(["extract", "paper.pdf", "-o", str(out)]) == 1


def test_configure_logging_prints_brackets_literally():
    configure_logging()
    console = get_console()
    with console.capture() as capture:
        logging.getLogger("t").error("source [p.1, p.2], we use [i] and [b]")

    assert "[p.1, p.2], we use [i] and [b]" in capture.get()


def test_extract_reports_pdftotext_stderr(tmp_path, caplog):
    out = tmp_path / "in.txt"
    error = subprocess.CalledProcessError(
        1, ["pdftotext"], stderr="Syntax Error: Couldn't read xref table\n"
    )
    with (
        patch("src.main.configure_logging"),
        patch("src.core.pdf_extractor.extract_pdf_text", side_effect=error),
    ):
        assert main(["extract", "paper.pdf", "-o", str(out)]) == 1

    assert "Couldn't read xref table" in caplog.text


@pytest.mark.parametrize(
    "command",
    [
        ["verify", "missing_en.txt", "missing_ko.txt"],
        ["dual", "missing_en.txt", "missing_ko.txt"],
        ["format", "missing_ko.txt"],
    ],
)
def test_commands_report_missing_input_file(tmp_path, monkeypatch, caplog, command):
    monkeypatch.chdir(tmp_path)

    with patch("src.main.configure_logging"):
        assert main(command) == 1
    assert "missing_" in caplog.text


@pytest.mark.parametrize(
    "command",
    [
        ["verify", "a_en.txt", "a_ko.txt"],
        ["dual", "a_en.txt", "a_ko.txt"],
        ["format", "a_ko.txt"],
        ["polish", "a_ko.txt", "--commas"],
        ["hwpx", "paper.pdf", "a_en.txt", "a_ko.txt"],
    ],
)
def test_commands_report_text_files_that_are_not_utf8(
    tmp_path, monkeypatch, caplog, command
):
    monkeypatch.chdir(tmp_path)
    _write(tmp_path / "a_en.txt", "p.1\nBody.\n")
    korean = tmp_path / "a_ko.txt"
    korean.write_bytes("p.1\n본문.\n".encode("cp949"))
    original = korean.read_bytes()

    with patch("src.main.configure_logging"):
        assert main(command) == 1

    (record,) = [r for r in caplog.records if r.levelname == "ERROR"]
    assert record.getMessage() == "UTF-8 텍스트 파일이 아닙니다: a_ko.txt"
    assert korean.read_bytes() == original


@pytest.mark.parametrize("command", ["verify", "terms-check"])
def test_term_file_that_is_not_utf8_is_named(tmp_path, caplog, command):
    source, terms = tmp_path / "a_en.txt", tmp_path / "terms.json"
    _write(source, "p.1\nBody.\n")
    terms.write_bytes('[{"term": "a", "translation": "가"}]'.encode("cp949"))
    arguments = {
        "verify": [str(source), str(source), "--glossary", str(terms)],
        "terms-check": [str(terms)],
    }

    with patch("src.main.configure_logging"):
        assert main([command, *arguments[command]]) == 1

    assert f"UTF-8 텍스트 파일이 아닙니다: {terms}" in caplog.text


def test_verify_default_glossary_resolves_from_project_root(
    tmp_path, monkeypatch, caplog
):
    root = tmp_path / "repo"
    root.mkdir()
    _write(
        root / "glossary.json",
        '[{"term": "transformer", "translation": "트랜스포머"}]',
    )
    work = tmp_path / "elsewhere"
    work.mkdir()
    src = _write(work / "s.txt", "  p.1\n\n  A transformer.\n\n")
    dst = _write(work / "d.txt", "  p.1\n\n  변환기.\n\n")
    monkeypatch.chdir(work)

    with (
        patch("src.main.PROJECT_ROOT", root),
        patch("src.main.configure_logging"),
    ):
        assert main(["verify", src, dst]) == 0
    assert "transformer → 트랜스포머 없음" in caplog.text


def test_glossary_env_overrides_the_project_root_glossary(
    tmp_path, monkeypatch, caplog
):
    root = tmp_path / "repo"
    root.mkdir()
    _write(root / "glossary.json", "not json")
    snapshot = _write(
        tmp_path / "snap.json",
        '[{"term": "transformer", "translation": "트랜스포머"}]',
    )
    work = tmp_path / "elsewhere"
    work.mkdir()
    src = _write(work / "s.txt", "  p.1\n\n  A transformer.\n\n")
    dst = _write(work / "d.txt", "  p.1\n\n  변환기.\n\n")
    monkeypatch.chdir(work)
    monkeypatch.setenv("THESIS_TRANSLATE_GLOSSARY", str(snapshot))

    with (
        patch("src.main.PROJECT_ROOT", root),
        patch("src.main.configure_logging"),
    ):
        assert main(["verify", src, dst]) == 0
    assert "transformer → 트랜스포머 없음" in caplog.text


def test_extract_keeps_glossary_compound_hyphen(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _write(root / "glossary.json", '[{"term": "long-term", "translation": "장기"}]')
    out = tmp_path / "paper_en.txt"

    with (
        patch("src.main.PROJECT_ROOT", root),
        patch(
            "src.core.pdf_extractor.extract_pdf_text",
            return_value="A long-\nterm study.\f",
        ),
        patch("src.main.configure_logging"),
    ):
        assert main(["extract", "paper.pdf", "-o", str(out)]) == 0
    assert "A long-term study." in out.read_text(encoding="utf-8")


def test_extract_warns_and_continues_on_malformed_glossary(tmp_path, caplog):
    root = tmp_path / "repo"
    root.mkdir()
    _write(root / "glossary.json", '{"not": "a list"}')
    out = tmp_path / "paper_en.txt"

    with (
        patch("src.main.PROJECT_ROOT", root),
        patch(
            "src.core.pdf_extractor.extract_pdf_text",
            return_value="A long-\nterm study.\f",
        ),
        patch("src.main.configure_logging"),
    ):
        assert main(["extract", "paper.pdf", "-o", str(out)]) == 0
    assert "용어 파일 오류" in caplog.text
    assert "A longterm study." in out.read_text(encoding="utf-8")


def _term_files(tmp_path, monkeypatch, paper_translation):
    monkeypatch.chdir(tmp_path)
    _write(
        tmp_path / "glossary.json",
        '[{"term": "unlearning", "translation": "언러닝"},'
        ' {"term": "habit", "translation": "습관"}]',
    )
    _write(
        tmp_path / "paper_terms.json",
        f'[{{"term": "Unlearning", "translation": "{paper_translation}"}},'
        ' {"term": "habit", "translation": "습관"}]',
    )
    return ["glossary.json", "paper_terms.json"]


def test_terms_check_reports_conflict_and_fails(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    files = _term_files(tmp_path, monkeypatch, "탈학습")
    before = [(tmp_path / f).read_bytes() for f in files]

    with patch("src.main.configure_logging"):
        assert main(["terms-check", *files]) == 1
    assert (
        "용어 충돌: unlearning → 언러닝 (glossary.json #1) 채택,"
        " Unlearning → 탈학습 (paper_terms.json #1) 가려짐"
    ) in caplog.text
    assert "같은 번역어 중복: habit → 습관 (paper_terms.json #2)" in caplog.text
    assert [(tmp_path / f).read_bytes() for f in files] == before


def test_terms_check_passes_with_only_duplicates(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    files = _term_files(tmp_path, monkeypatch, "언러닝")

    with patch("src.main.configure_logging"):
        assert main(["terms-check", *files]) == 0
    assert "용어 충돌" not in caplog.text
    assert "같은 번역어 중복: Unlearning → 언러닝" in caplog.text


def test_terms_check_fails_on_malformed_file(tmp_path, caplog):
    bad = _write(tmp_path / "g.json", '{"not": "a list"}')

    with patch("src.main.configure_logging"):
        assert main(["terms-check", bad]) == 1
    assert "용어 파일 오류" in caplog.text


def test_terms_check_fails_on_missing_named_file(tmp_path, caplog):
    gloss = _write(tmp_path / "g.json", '[{"term": "a", "translation": "가"}]')

    with patch("src.main.configure_logging"):
        assert main(["terms-check", gloss, str(tmp_path / "typo.json")]) == 1
    assert "typo.json" in caplog.text


def test_terms_check_names_file_with_invalid_json(tmp_path, caplog):
    bad = _write(tmp_path / "paper_terms.json", '[{"term": "a",}]')

    with patch("src.main.configure_logging"):
        assert main(["terms-check", bad]) == 1
    assert "paper_terms.json" in caplog.text


def test_terms_check_ignores_repeated_path(tmp_path, monkeypatch, caplog):
    files = _term_files(tmp_path, monkeypatch, "언러닝")
    caplog.set_level(logging.INFO)

    with patch("src.main.configure_logging"):
        assert main(["terms-check", *files, "./glossary.json"]) == 0
    assert "같은 번역어 중복 2건" in caplog.text


def test_terms_check_reports_unreadable_file(tmp_path, caplog):
    gloss = _write(tmp_path / "g.json", "[]")

    with (
        patch("src.main.configure_logging"),
        patch(
            "src.core.alignment.Path.read_text",
            side_effect=PermissionError(13, "denied"),
        ),
    ):
        assert main(["terms-check", gloss]) == 1
    assert "용어 파일 오류" in caplog.text


def test_terms_check_source_uses_verify_paths(tmp_path, monkeypatch, caplog):
    _term_files(tmp_path, monkeypatch, "탈학습")
    monkeypatch.delenv("THESIS_TRANSLATE_GLOSSARY", raising=False)
    _write(tmp_path / "paper_en.txt", "")

    with (
        patch("src.main.PROJECT_ROOT", tmp_path),
        patch("src.main.configure_logging"),
    ):
        assert main(["terms-check", "--source", "paper_en.txt"]) == 1
    assert "glossary.json #1) 채택" in caplog.text
    assert "paper_terms.json #1) 가려짐" in caplog.text


def test_terms_check_defaults_to_glossary_env(tmp_path, monkeypatch, caplog):
    snapshot = _write(
        tmp_path / "snapshot.json",
        '[{"term": "a", "translation": "가"}, {"term": "A", "translation": "나"}]',
    )
    monkeypatch.setenv("THESIS_TRANSLATE_GLOSSARY", snapshot)

    with patch("src.main.configure_logging"):
        assert main(["terms-check"]) == 1
    assert "snapshot.json #2) 가려짐" in caplog.text


def test_terms_check_source_skips_missing_paper_terms(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    gloss = _write(tmp_path / "g.json", '[{"term": "a", "translation": "가"}]')
    monkeypatch.setenv("THESIS_TRANSLATE_GLOSSARY", gloss)
    source = _write(tmp_path / "paper_en.txt", "")

    with patch("src.main.configure_logging"):
        code = main(["terms-check", "--source", source])
    assert code == 0
    assert "충돌 0건" in caplog.text


ARGPARSE_USAGE_ERROR = 2


def test_terms_check_rejects_files_with_source(tmp_path):
    gloss = _write(tmp_path / "g.json", "[]")

    with patch("src.main.configure_logging"), pytest.raises(SystemExit) as exc:
        main(["terms-check", gloss, "--source", "paper_en.txt"])
    assert exc.value.code == ARGPARSE_USAGE_ERROR


def test_terms_check_fails_on_missing_source(tmp_path, monkeypatch, caplog):
    gloss = _write(tmp_path / "g.json", "[]")
    monkeypatch.setenv("THESIS_TRANSLATE_GLOSSARY", gloss)

    with patch("src.main.configure_logging"):
        assert main(["terms-check", "--source", str(tmp_path / "papr_en.txt")]) == 1
    assert "papr_en.txt" in caplog.text


def test_terms_check_names_skipped_defaults(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    monkeypatch.setenv("THESIS_TRANSLATE_GLOSSARY", str(tmp_path / "gone.json"))

    with patch("src.main.configure_logging"):
        assert main(["terms-check"]) == 0
    assert "gone.json" in caplog.text
    assert "검사할 용어 파일이 없습니다" in caplog.text


def test_polish_commas_removes_comma_after_connective_ending(tmp_path, monkeypatch):
    gloss = tmp_path / "glossary.json"
    gloss.write_text("[]", encoding="utf-8")
    monkeypatch.setenv("THESIS_TRANSLATE_GLOSSARY", str(gloss))
    terms = tmp_path / "paper_terms.json"
    terms.write_text(
        '[{"term": "report and record", "translation": "보고하고, 기록하기"}]',
        encoding="utf-8",
    )
    source = tmp_path / "paper_en.txt"
    source.write_text(
        "  p.3\n\n  They collect and analyse.\n\n  Kim (2020) surveyed 1,000.\n\n"
        "  Report and record.\n\n",
        encoding="utf-8",
    )
    korean = tmp_path / "paper_ko.txt"
    korean.write_text(
        "  p.3\n\n  연구자는 자료를 수집하며, 분석하고, 해석한다.\n\n"
        "  김(Kim, 2020)은 1,000명을 조사했지만, 결과는 같았다.\n\n"
        "  보고하고, 기록하기를 반복하고, 확인한다.\n\n",
        encoding="utf-8",
    )

    assert main(["polish", "--commas", str(korean)]) == 0

    assert korean.read_text(encoding="utf-8") == (
        "  p.3\n\n  연구자는 자료를 수집하며 분석하고 해석한다.\n\n"
        "  김(Kim, 2020)은 1,000명을 조사했지만 결과는 같았다.\n\n"
        "  보고하고, 기록하기를 반복하고 확인한다.\n\n"
    )
    assert main(["verify", str(source), str(korean)]) == 0


def test_polish_requires_a_rule(tmp_path):
    korean = tmp_path / "paper_ko.txt"
    korean.write_text("  분석하고, 해석한다.\n", encoding="utf-8")

    assert main(["polish", str(korean)]) == 1
    assert korean.read_text(encoding="utf-8") == "  분석하고, 해석한다.\n"


def test_extract_skips_table_filter_when_pdf_tables_cannot_be_read(tmp_path, caplog):
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.4 broken")
    out = tmp_path / "in.txt"

    with (
        patch("src.main.configure_logging"),
        patch("src.core.pdf_extractor.extract_pdf_text", return_value="Body.") as ext,
    ):
        code = main(["extract", str(pdf), "-o", str(out)])

    assert code == 0
    ext.assert_called_once_with(str(pdf), first_pdf_page=1, tables={})
    assert "표 위치를 읽지 못해" in caplog.text


def test_extract_skips_table_filter_on_unexpected_pdf_errors(tmp_path, caplog):
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF")
    out = tmp_path / "in.txt"

    with (
        patch("src.main.configure_logging"),
        patch(
            "src.core.pdf_extractor.read_paper_pdf", side_effect=IndexError("no rows")
        ),
        patch("src.core.pdf_extractor.extract_pdf_text", return_value="Body."),
    ):
        assert main(["extract", str(pdf), "-o", str(out)]) == 0
    assert "표 위치를 읽지 못해" in caplog.text


def test_extract_judges_scans_before_cleanup_empties_table_pages(tmp_path):
    out = tmp_path / "in.txt"

    def text(*_args, clean=True, **_kwargs):
        return "Title\f\f\f" if clean else "Title\fRows\fRows\f"

    with patch("src.core.pdf_extractor.extract_pdf_text", side_effect=text):
        assert main(["extract", "paper.pdf", "-o", str(out)]) == 0
    assert out.read_text(encoding="utf-8") == "  p.1\n\n  Title\n\n  p.2\n\n  p.3\n\n"


def test_forced_extract_does_not_skip_a_missing_directory(tmp_path):
    original = tmp_path / "paper_en.txt"
    original.write_text("hand edited", encoding="utf-8")
    output = tmp_path / "missing" / ".." / original.name

    with patch("src.core.pdf_extractor.extract_pdf_text", return_value="New."):
        code = main(["extract", "paper.pdf", "--force", "-o", str(output)])

    assert original.read_text(encoding="utf-8") == "hand edited"
    assert code == 1


@pytest.mark.parametrize("force", [False, True])
def test_extract_resolves_parent_after_directory_symlink(tmp_path, force):
    real = tmp_path / "real"
    (real / "child").mkdir(parents=True)
    link = tmp_path / "link"
    link.symlink_to(real / "child", target_is_directory=True)
    output = link / ".." / "paper_en.txt"
    command = ["extract", "paper.pdf", "-o", str(output)]
    if force:
        (real / output.name).write_text("old", encoding="utf-8")
        command.append("--force")

    with patch("src.core.pdf_extractor.extract_pdf_text", return_value="New."):
        assert main(command) == 0

    assert (real / output.name).read_text(encoding="utf-8") == "  p.1\n\n  New.\n\n"
    assert not (tmp_path / output.name).exists()


def test_forced_extract_rejects_a_link_through_a_missing_directory(tmp_path):
    output = tmp_path / "paper_en.txt"
    output.symlink_to("missing/../new.txt")

    with patch("src.core.pdf_extractor.extract_pdf_text", return_value="New."):
        code = main(["extract", "paper.pdf", "--force", "-o", str(output)])

    assert code == 1
    assert output.is_symlink()
    assert not (tmp_path / "new.txt").exists()


def test_forced_extract_creates_a_missing_leaf_through_links(tmp_path):
    output = tmp_path / "paper_en.txt"
    output.symlink_to("alias")
    (tmp_path / "alias").symlink_to("new.txt")

    with patch("src.core.pdf_extractor.extract_pdf_text", return_value="New."):
        assert main(["extract", "paper.pdf", "--force", "-o", str(output)]) == 0

    assert output.is_symlink()
    assert (tmp_path / "alias").is_symlink()
    assert (tmp_path / "new.txt").read_text(encoding="utf-8") == "  p.1\n\n  New.\n\n"
