"""Exercise native HWPX export through the public CLI."""

from __future__ import annotations

import json
import shutil
from typing import TYPE_CHECKING
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from pdfminer.pdfdocument import PDFPasswordIncorrect
from pdfminer.pdfexceptions import PDFValueError
from pdfminer.psexceptions import PSEOF
from pdfplumber.utils.exceptions import MalformedPDFException, PdfminerException

from src.core.paper_pdf import (
    Bibliography,
    PaperPDF,
    PaperTable,
    aligned_table_caption,
    heading_levels,
    read_paper_pdf,
    text_key,
)
from src.main import main

if TYPE_CHECKING:
    from pathlib import Path


def _pdf(
    path: Path,
    *,
    second_page: str | None = None,
    metadata_title: bool = True,
    author: str = "Jane Example",
) -> None:
    lines = [
        (760, "Learning Again"),
        (740, author),
        (720, "1 Example University"),
        (700, "Example Handbook"),
        (680, "DOI: 10.5555/example"),
        (660, "Pages: 452-452"),
        (640, "Copyright 2025 CC BY 4.0"),
        (620, "References"),
        (610, "Introduction"),
        (590, "1. Learning Processes"),
        (570, "1.1 First steps"),
        (550, "1.1.1 An example"),
        (520, "Table 1. Learning plan"),
        (435, "Note. Source note."),
        (422, "This note continues."),
        (400, "References"),
        (380, "Example, J. (2020). Learning to learn."),
        (365, "Example Press."),
        (345, "[2] Other, P. Work in progress."),
        (315, "Appendix A. Questionnaire"),
        (300, "Original appendix text."),
    ]
    stream = "\n".join(f"BT /F1 12 Tf 54 {y} Td ({_escape(s)}) Tj ET" for y, s in lines)
    stream += "\n54 450 300 54 re S\n204 450 m 204 504 l S\n54 477 m 354 477 l S\n"
    for x, y, s in [
        (64, 487, "Step"),
        (214, 487, "Action"),
        (64, 460, "1"),
        (214, 460, "Learn"),
    ]:
        stream += f"BT /F1 10 Tf {x} {y} Td ({s}) Tj ET\n"
    streams = [stream]
    if second_page is not None:
        rest = "BT /F1 20 Tf 54 803 Td (This is not the title) Tj ET\n"
        if second_page:
            rest += f"BT /F1 12 Tf 54 752 Td ({_escape(second_page)}) Tj ET\n"
        rest += "54 682 300 54 re S\n204 682 m 204 736 l S\n54 709 m 354 709 l S\n"
        for x, y, text in [
            (64, 719, "Step"),
            (214, 719, "Action"),
            (64, 692, "2"),
            (214, 692, "Apply"),
        ]:
            rest += f"BT /F1 10 Tf {x} {y} Td ({text}) Tj ET\n"
        streams.append(rest)
    kids = " ".join(f"{index} 0 R" for index in range(5, 5 + len(streams) * 2, 2))
    title = b"/Title (Learning Again) " if metadata_title else b""
    elements = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {len(streams)} >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< "
        + title
        + f"/Author ({_escape(author)}) ".encode()
        + b"/Publication (Example Handbook) /Affiliation (Example University) >>",
    ]
    for index, content in enumerate(streams):
        elements += [
            (
                "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
                "/Resources << /Font << /F1 3 0 R >> >> "
                f"/Contents {6 + index * 2} 0 R >>"
            ).encode(),
            f"<< /Length {len(content)} >>\nstream\n{content}endstream".encode(),
        ]
    pdf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, obj in enumerate(elements, 1):
        offsets.append(len(pdf))
        pdf += f"{index} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(pdf)
    pdf += f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode()
    for offset in offsets[1:]:
        pdf += f"{offset:010} 00000 n \n".encode()
    pdf += f"trailer\n<< /Size {len(offsets)} /Root 1 0 R /Info 4 0 R >>\n".encode()
    pdf += f"startxref\n{xref}\n%%EOF\n".encode()
    path.write_bytes(pdf)


def _escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace("(", r"\(").replace(")", r"\)")


@pytest.fixture
def inputs(tmp_path: Path) -> tuple[Path, Path, Path]:
    pdf = tmp_path / "paper.pdf"
    source = tmp_path / "paper_en.txt"
    korean = tmp_path / "paper_ko.txt"
    _pdf(pdf)
    source.write_text(
        "p.452\nLearning Again\nIntroduction\n1. Learning Processes\n"
        "1.1 First steps\n1.1.1 An example\nUnlearning precedes learning.\n"
        "Unlearning is ongoing.\nTable 1. Learning plan\nNote. Source note.\n",
        encoding="utf-8",
    )
    korean.write_text(
        "  p.452\n\n  다시 배우기\n서론\n1. 학습 과정\n1.1 첫 단계\n"
        "1.1.1 사례\n언러닝 (unlearning)이 학습에 앞선다.\n언러닝은 계속된다.\n"
        "표 1: 학습 계획\n주. 표의 출처.\n",
        encoding="utf-8",
    )
    return pdf, source, korean


def _parts(path: Path) -> tuple[ET.Element, ET.Element]:
    with ZipFile(path) as document:
        assert document.namelist()[0] == "mimetype"
        assert document.getinfo("mimetype").compress_type == 0
        return (
            ET.fromstring(document.read("Contents/header.xml")),
            ET.fromstring(document.read("Contents/section0.xml")),
        )


def _find(element: ET.Element, expression: str) -> ET.Element:
    result = element.find(expression)
    assert result is not None, expression
    return result


def _text(element: ET.Element) -> str:
    return "".join(n.text or "" for n in element.findall(".//{*}t"))


def test_exports_formatted_translation_with_real_table(
    inputs: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    pdf, source, korean = inputs
    original_translation = korean.read_bytes()
    tables = tmp_path / "translated.json"
    assert main(["hwpx-tables", str(pdf), "-o", str(tables)]) == 0
    extracted = json.loads(tables.read_text())
    assert extracted["1"]["rows"] == [["Step", "Action"], ["1", "Learn"]]
    assert extracted["1"].pop("note") == "Source note. This note continues."
    extracted["1"]["rows"] = [["단계", "활동"], ["1", "학습"]]
    tables.write_text(json.dumps(extracted, ensure_ascii=False), encoding="utf-8")
    source.with_name("paper_terms.json").write_text(
        '[{"term":"unlearning","translation":"언러닝"}]', encoding="utf-8"
    )
    assert (
        main(["hwpx", str(pdf), str(source), str(korean), "--tables", str(tables)]) == 0
    )
    assert korean.read_bytes() == original_translation
    header, section = _parts(korean.with_suffix(".hwpx"))
    paras = {_text(p): p for p in section.findall("{*}p")}
    styles = {p.attrib["id"]: p for p in header.findall(".//{*}paraPr")}
    chars = {p.attrib["id"]: p for p in header.findall(".//{*}charPr")}
    for level, heading in enumerate(("1. 학습 과정", "1.1 첫 단계", "1.1.1 사례")):
        paragraph_style = styles[paras[heading].attrib["paraPrIDRef"]]
        node = paragraph_style.find("{*}heading")
        assert node is not None
        assert (node.get("type"), node.get("level")) == ("OUTLINE", str(level))
    marker = paras["[p.452]"].find("{*}run")
    assert marker is not None
    marker_style = chars[marker.attrib["charPrIDRef"]]
    assert marker_style.attrib["height"] == "900"
    assert marker_style.attrib["textColor"] != "#000000"
    term = paras["언러닝(unlearning)이 학습에 앞선다."]
    assert [_text(run) for run in term.findall("{*}run")] == [
        "언러닝",
        "(unlearning)",
        "이 학습에 앞선다.",
    ]
    body_style = styles[term.attrib["paraPrIDRef"]]
    assert float(_find(body_style, ".//{*}intent").attrib["value"]) > 0
    assert _find(body_style, ".//{*}lineSpacing").attrib["value"] == "160"
    assert "(unlearning)" not in _text(paras["언러닝은 계속된다."])
    reference = paras["Example, J. (2020). Learning to learn. Example Press."]
    assert (
        float(
            _find(styles[reference.attrib["paraPrIDRef"]], ".//{*}intent").attrib[
                "value"
            ]
        )
        < 0
    )
    assert "[2] Other, P. Work in progress." in paras
    text = _text(section)
    for value in (
        "Jane Example",
        "Example University",
        "Example Handbook",
        "452",
        "CC BY 4.0",
        "https://doi.org/10.5555/example",
        "AI 번역 후 검토",
    ):
        assert value in text
    assert section.find(".//{*}footer//{*}autoNum[@numType='PAGE']") is not None
    assert section.find(".//{*}header") is None
    _assert_native_tables(header, section, styles, chars)


def _assert_native_tables(
    header: ET.Element,
    section: ET.Element,
    styles: dict[str, ET.Element],
    chars: dict[str, ET.Element],
) -> None:
    native_tables = section.findall(".//{*}tbl")
    bibliography_box, table = native_tables
    bibliography_box_height = int(
        _find(bibliography_box, ".//{*}cellSz").attrib["height"]
    )
    minimum_ten_line_height = 13_500
    assert bibliography_box_height >= minimum_ten_line_height
    assert _find(bibliography_box, "{*}pos").get("treatAsChar") == "0"
    assert table.get("repeatHeader") == "1"
    assert [_text(cell) for cell in table.findall(".//{*}tc")] == [
        "단계",
        "활동",
        "1",
        "학습",
    ]
    assert section.find(".//{*}pic") is None
    body = section.findall("{*}p")
    anchor = next(
        i
        for i, p in enumerate(body)
        if p.find(".//{*}tbl[@repeatHeader='1']") is not None
    )
    caption = body[anchor - 1]
    assert _text(caption) == "표 1. 학습 계획"
    caption_style = styles[caption.attrib["paraPrIDRef"]]
    assert _find(caption_style, "{*}breakSetting").get("keepWithNext") == "1"
    assert _find(caption_style, "{*}align").get("horizontal") == "CENTER"
    caption_char = chars[_find(caption, "{*}run").attrib["charPrIDRef"]]
    assert caption_char.attrib["height"] == "1100"
    assert caption_char.find("{*}bold") is not None
    _assert_academic_borders(header, table, styles)
    assert _text(body[anchor + 1]) == "주. 표의 출처."


def _assert_academic_borders(
    header: ET.Element, table: ET.Element, styles: dict[str, ET.Element]
) -> None:
    fills = {f.attrib["id"]: f for f in header.findall(".//{*}borderFill")}

    def side(cell: ET.Element, name: str) -> tuple[str | None, str | None]:
        border = _find(fills[cell.attrib["borderFillIDRef"]], f"{{*}}{name}Border")
        return border.get("type"), border.get("width")

    head_first, head_last, body_first, body_last = table.findall(".//{*}tc")
    head_fill = _find(fills[head_first.attrib["borderFillIDRef"]], ".//{*}winBrush")
    assert head_fill.get("faceColor") == "#D9D9D9"
    assert side(head_first, "top") == ("SOLID", "0.4 mm")
    assert side(head_first, "bottom")[0] == "DOUBLE_SLIM"
    assert side(head_first, "left")[0] == "NONE"
    assert side(head_last, "right")[0] == "NONE"
    assert side(head_first, "right") == ("SOLID", "0.12 mm")
    assert side(body_first, "left")[0] == "NONE"
    assert side(body_last, "bottom") == ("SOLID", "0.4 mm")
    assert side(body_last, "right")[0] == "NONE"
    for cell in (head_first, body_last):
        paragraph = _find(cell, ".//{*}p")
        cell_style = styles[paragraph.attrib["paraPrIDRef"]]
        assert _find(cell_style, "{*}align").get("horizontal") == "CENTER"


def test_export_rejects_misalignment_before_creating_a_file(
    inputs: tuple[Path, Path, Path],
) -> None:
    pdf, source, korean = inputs
    korean.write_text("p.453\n번역\n", encoding="utf-8")
    assert main(["hwpx", str(pdf), str(source), str(korean)]) == 1
    assert not korean.with_suffix(".hwpx").exists()


def test_hwpx_rejects_translation_without_paragraphs(
    inputs: tuple[Path, Path, Path],
) -> None:
    pdf, source, korean = inputs
    for path in (source, korean):
        path.write_text("p.1\np.2\n", encoding="utf-8")

    assert main(["hwpx", str(pdf), str(source), str(korean)]) == 1
    assert not korean.with_suffix(".hwpx").exists()


def test_export_rejects_changed_cell_grid(
    inputs: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    pdf, source, korean = inputs
    tables = tmp_path / "wrong.json"
    tables.write_text('{"1":{"rows":[["one cell"]]}}', encoding="utf-8")
    assert (
        main(["hwpx", str(pdf), str(source), str(korean), "--tables", str(tables)]) == 1
    )
    assert not korean.with_suffix(".hwpx").exists()


def test_export_refuses_to_replace_existing_output(
    inputs: tuple[Path, Path, Path],
) -> None:
    pdf, source, korean = inputs
    output = korean.with_suffix(".hwpx")
    output.write_bytes(b"existing")
    assert main(["hwpx", str(pdf), str(source), str(korean)]) == 1
    assert output.read_bytes() == b"existing"


def test_export_force_replaces_existing_output(
    inputs: tuple[Path, Path, Path],
) -> None:
    pdf, source, korean = inputs
    output = korean.with_suffix(".hwpx")
    output.write_bytes(b"existing")
    assert main(["hwpx", str(pdf), str(source), str(korean), "--force"]) == 0
    assert output.read_bytes().startswith(b"PK")


def test_page_without_content_gets_no_marker(
    inputs: tuple[Path, Path, Path],
) -> None:
    pdf, source, korean = inputs
    source.write_text("p.451\n" + source.read_text(encoding="utf-8"), encoding="utf-8")
    korean.write_text("p.451\n" + korean.read_text(encoding="utf-8"), encoding="utf-8")
    assert main(["hwpx", str(pdf), str(source), str(korean)]) == 0
    _, section = _parts(korean.with_suffix(".hwpx"))
    texts = [_text(p) for p in section.findall("{*}p")]
    assert "[p.451]" not in texts
    assert "[p.452]" in texts


def test_reference_boundaries_preserve_toc_and_translated_appendix(
    inputs: tuple[Path, Path, Path],
) -> None:
    pdf, source, korean = inputs
    source.write_text(
        "p.451\nLearning Again\nContents\nReferences\np.452\nIntroduction\n"
        "The study continued.\nReferences\nExample, J. (2020). Learning to learn.\n"
        "Appendix A. Questionnaire\nOriginal appendix text.\n",
        encoding="utf-8",
    )
    korean.write_text(
        "p.451\n다시 배우기\n차례\n참고문헌\np.452\n서론\n연구가 이어졌다.\n"
        "참고문헌\n예시 번역\n부록 A. 설문지\n번역한 부록 내용.\n",
        encoding="utf-8",
    )
    assert main(["hwpx", str(pdf), str(source), str(korean)]) == 0
    _, section = _parts(korean.with_suffix(".hwpx"))
    text = _text(section)
    assert text.index("연구가 이어졌다.") < text.index("Example, J. (2020).")
    assert text.index("Example, J. (2020).") < text.index("번역한 부록 내용.")
    assert "Original appendix text." not in text
    assert "예시 번역" not in text


@pytest.mark.parametrize("pdf_entries", [True, False])
@pytest.mark.parametrize(
    "prose",
    [
        "The effect persisted.",
        "Smith and Lee (2020) found an effect.",
        "1. How often do you read?",
    ],
)
def test_explicit_heading_ends_aligned_references(
    inputs: tuple[Path, Path, Path], prose: str, *, pdf_entries: bool
) -> None:
    pdf, source, korean = inputs
    if not pdf_entries:
        _one_page_pdf(pdf, _caption(50, 100, "Learning Again"))
    source.write_text(
        "Learning Again\nReferences\nExample, J. (2020). Learning to learn.\n"
        f"p.453\n## Additional analyses\n{prose}\n",
        encoding="utf-8",
    )
    korean.write_text(
        "다시 배우기\n참고문헌\n예시 번역\np.453\n## 추가 분석\n효과가 지속됐다.\n",
        encoding="utf-8",
    )

    assert main(["hwpx", str(pdf), str(source), str(korean)]) == 0
    _, section = _parts(korean.with_suffix(".hwpx"))
    texts = [_text(p) for p in section.findall("{*}p")]
    start = texts.index("[p.453]")
    assert texts[start : start + 3] == ["[p.453]", "추가 분석", "효과가 지속됐다."]
    assert "예시 번역" not in texts


@pytest.mark.parametrize("pdf_entries", [True, False])
@pytest.mark.parametrize(
    "prefix",
    [
        "",
        "### Books\n",
        "Works marked * are included.\n",
        "Works marked * are included.\n### Books\n",
    ],
)
def test_bibliography_subheadings_keep_original_entries(
    inputs: tuple[Path, Path, Path], prefix: str, *, pdf_entries: bool
) -> None:
    pdf, source, korean = inputs
    if not pdf_entries:
        _one_page_pdf(pdf, _caption(50, 100, "Learning Again"))
    first = "Example, J. (2020). Learning to learn. Example Press."
    second = "[2] Other, P. Work in progress."
    source.write_text(
        f"Learning Again\nReferences\n## Primary sources\n{prefix}p.2\n{first}\n"
        f"## Secondary sources\n{second}\n## Further work\nMore analysis.\n",
        encoding="utf-8",
    )
    korean.write_text(
        f"다시 배우기\n참고문헌\n## 1차 문헌\n{prefix}p.2\n첫 문헌 번역\n"
        "## 2차 문헌\n둘째 문헌 번역\n## 후속 연구\n추가 분석.\n",
        encoding="utf-8",
    )

    assert main(["hwpx", str(pdf), str(source), str(korean)]) == 0
    _, section = _parts(korean.with_suffix(".hwpx"))
    texts = [_text(p) for p in section.findall("{*}p")]
    if not pdf_entries and "### Books" in prefix:
        assert first not in texts
        assert texts.count("첫 문헌 번역") == 1
    else:
        assert texts.count(first) == 1
        assert "첫 문헌 번역" not in texts
    assert texts.count(second) == 1
    assert "둘째 문헌 번역" not in texts
    assert "추가 분석." in texts


def _without_pdf_entries(
    inputs: tuple[Path, Path, Path], original: str, translated: str
) -> list[str]:
    pdf, source, korean = inputs
    _one_page_pdf(pdf, _caption(50, 100, "Learning Again"))
    source.write_text(f"Learning Again\nReferences\n{original}\n", encoding="utf-8")
    korean.write_text(f"다시 배우기\n참고문헌\n{translated}\n", encoding="utf-8")

    assert main(["hwpx", str(pdf), str(source), str(korean)]) == 0
    _, section = _parts(korean.with_suffix(".hwpx"))
    texts = [_text(p) for p in section.findall("{*}p")]
    return texts[texts.index("참고문헌") + 1 :]


@pytest.mark.parametrize(
    "entry",
    [
        "World Health Organization. (2020). Health report.",
        "Centers for Disease Control and Prevention (2020). Health report.",
        "van der Berg and Smith (2020). Work.",
        "García y Pérez (2020). Work.",
        "Smith and Lee (2020). Working together.",
        "1. Smith J, Lee K. A title. Nature. 2020;1:2-3.",
        "2. Lee K. A title. Nature. 2020;1(2):3-4.",
        "[1] J. Smith, A title, Nature, 2020.",
        "[2] J.-P. van der Berg and É. Lee. A title. 2020.",
        "[3] J. A. Smith et al., A title, 2020.",
        "World Health Organization (WHO). (2020). Health report.",
        "World Health Organization [WHO]. (2020). Health report.",
        "[4] J. Smith et al. A title. 2020.",
        "[5] J. Smith et al. (2020). A title.",
        "National center for education statistics. (2020). Health report.",
        "hooks, b. (2000). Work.",
    ],
)
def test_fallback_entry(inputs: tuple[Path, Path, Path], entry: str) -> None:
    assert _without_pdf_entries(
        inputs, f"## Sources\n{entry}", "## 자료\n문헌 번역"
    ) == ["자료", entry]


@pytest.mark.parametrize(
    "entry",
    [
        "Smith, J. (2020). Title.",
        "Smith, J. A. (2020). Title. Press.",
        "Smith, J., & Lee, K. (2020). Title.",
        "Smith, J. A., et al. (2020). Title.",
    ],
)
def test_author_list_under_references(
    inputs: tuple[Path, Path, Path], entry: str
) -> None:
    assert _without_pdf_entries(inputs, entry, "문헌 번역") == [entry]


@pytest.mark.parametrize("pdf_entries", [True, False])
@pytest.mark.parametrize("nested", [True, False])
def test_resumed_entry_keeps_surrounding_prose(
    inputs: tuple[Path, Path, Path], *, pdf_entries: bool, nested: bool
) -> None:
    pdf, source, korean = inputs
    entry = "Smith, J. (2020). A."
    stream = _caption(50, 100, "Learning Again")
    if pdf_entries:
        stream += _caption(50, 150, "References") + _caption(50, 180, _escape(entry))
    _one_page_pdf(pdf, stream)
    assert read_paper_pdf(pdf).references == ([entry] if pdf_entries else [])
    source.write_text(
        "Learning Again\nReferences\n## About\nNote.\n## Further\nProse.\n"
        + ("### Key source\n" if nested else "")
        + f"{entry}\nMore prose.\n",
        encoding="utf-8",
    )
    korean.write_text(
        "다시 배우기\n참고문헌\n## 안내\n설명.\n## 추가 분석\n본문.\n"
        + ("### 주요 출처\n" if nested else "")
        + "문헌 번역\n이어지는 본문.\n",
        encoding="utf-8",
    )

    assert main(["hwpx", str(pdf), str(source), str(korean)]) == 0
    _, section = _parts(korean.with_suffix(".hwpx"))
    texts = [_text(p) for p in section.findall("{*}p")]
    assert "추가 분석" in texts
    assert "본문." in texts
    assert "이어지는 본문." in texts
    expected, unexpected = (entry, "문헌 번역") if pdf_entries else ("문헌 번역", entry)
    assert texts.count(expected) == 1
    assert unexpected not in texts


@pytest.mark.parametrize(
    "prose",
    [
        "1. Vitamin D. How often did you take it in 2019?",
        "2. Study II. Participants were recruited in 2019.",
        "2. Study II. Participants were recruited in 2019; 45 completed it.",
    ],
)
def test_numbered_prose_with_year(inputs: tuple[Path, Path, Path], prose: str) -> None:
    texts = _without_pdf_entries(
        inputs, f"## Survey\nRead this.\n{prose}", "## 설문\n안내문.\n번역된 항목."
    )
    assert texts == ["설문", "안내문.", "번역된 항목."]


@pytest.mark.parametrize(
    "prose",
    [
        "The sample was drawn from Smith (2020). It covers 40 schools.",
        "We followed the procedure of Smith et al. (2020). It covers 40 schools.",
        "1. Later, A. Smith rated each item.",
        "In the second condition, A. Smith rated each item.",
        "Later, A. Smith rated each item.",
    ],
)
def test_data_sources_keeps_prose(inputs: tuple[Path, Path, Path], prose: str) -> None:
    texts = _without_pdf_entries(
        inputs, f"## Data sources\n{prose}", "## 자료 출처\n번역된 본문."
    )
    assert texts == ["자료 출처", "번역된 본문."]


@pytest.mark.parametrize(
    "prose",
    [
        "[1] J. Smith rated each item, then A. Lee checked it.",
        "[2] J. Smith and A. Lee rated each item in 2020.",
        "The World Health Organization (WHO) (2020). It covers 40 schools.",
        "We used data from the World Health Organization (WHO) in (2020).",
        "[1] J. Smith et al. rated each item independently.",
        "[1] J. Smith et al. (2020) rated each item independently.",
        "The sample was drawn from Smith (2020). It covers 40 schools.",
        "We followed the procedure of Smith et al. (2020). It covers 40 schools.",
    ],
)
def test_sources_keeps_prose(inputs: tuple[Path, Path, Path], prose: str) -> None:
    texts = _without_pdf_entries(
        inputs, f"## Sources\n{prose}", "## 자료\n번역된 본문."
    )
    assert texts == ["자료", "번역된 본문."]


@pytest.mark.parametrize("page", ["", "p.453\n"])
def test_split_entry_after_subheading(
    inputs: tuple[Path, Path, Path], page: str
) -> None:
    pdf, source, korean = inputs
    source.write_text(
        "Learning Again\nReferences\n## Books\n"
        "Example, J. (2020).\nLearning to learn.\nA different publisher.\n"
        f"Example, J. (2020).\nLearning to learn.\n{page}Example Press.\n"
        "Further discussion.\n",
        encoding="utf-8",
    )
    korean.write_text(
        "다시 배우기\n참고문헌\n## 도서\n"
        "다른 저자\n다른 제목\n다른 출판사\n"
        f"저자 번역\n제목 번역\n{page}출판사 번역\n추가 논의.\n",
        encoding="utf-8",
    )

    assert main(["hwpx", str(pdf), str(source), str(korean)]) == 0
    _, section = _parts(korean.with_suffix(".hwpx"))
    texts = [_text(p) for p in section.findall("{*}p")]
    assert texts.count("Example, J. (2020). Learning to learn. Example Press.") == 1
    start = texts.index("도서")
    assert texts[start : texts.index("추가 논의.")] == [
        "도서",
        "다른 저자",
        "다른 제목",
        "다른 출판사",
    ] + (["[p.453]"] if page else [])


def test_split_pdf_entry(inputs: tuple[Path, Path, Path]) -> None:
    pdf, source, korean = inputs
    source.write_text(
        "Learning Again\nReferences\nExample, J. (2020). Learning to learn.\n"
        "Example Press.\n",
        encoding="utf-8",
    )
    korean.write_text(
        "다시 배우기\n참고문헌\n제목 번역\n출판사 번역\n", encoding="utf-8"
    )

    assert main(["hwpx", str(pdf), str(source), str(korean)]) == 0
    _, section = _parts(korean.with_suffix(".hwpx"))
    assert _text(section).count("Example Press.") == 1
    assert "제목 번역" not in _text(section)
    assert "출판사 번역" not in _text(section)


def test_cited_analysis(inputs: tuple[Path, Path, Path]) -> None:
    texts = _without_pdf_entries(
        inputs,
        "## Further analysis\nThe effect persisted.\n"
        "This agrees with Smith (2020). It held.\n"
        "We saw Smith (2020). It held.\nEnd.",
        "## 추가 분석\n효과가 지속됐다.\n"
        "Smith(2020)와 일치하는 결과다. 효과가 유지됐다.\n후속 인용문.\n끝.",
    )
    assert texts == [
        "추가 분석",
        "효과가 지속됐다.",
        "Smith(2020)와 일치하는 결과다. 효과가 유지됐다.",
        "후속 인용문.",
        "끝.",
    ]


@pytest.mark.parametrize("pdf_entries", [True, False])
@pytest.mark.parametrize("level", ["##", "###"])
@pytest.mark.parametrize("heading", ["Books", "Key sources"])
def test_separate_reference_note(
    inputs: tuple[Path, Path, Path], level: str, heading: str, *, pdf_entries: bool
) -> None:
    pdf, source, korean = inputs
    if not pdf_entries:
        _one_page_pdf(pdf, _caption(50, 100, "Learning Again"))
    first = "Example, J. (2020). Learning to learn. Example Press."
    second = "[2] Other, P. Work in progress."
    source.write_text(
        f"Learning Again\nReferences\n{level} About this list\n"
        f"Works marked * are included.\n## {heading}\n{first}\n{second}\n"
        "## Further analysis\nThe effect persisted.\n"
        "## Survey\n1. How often do you read?\n"
        f"Appendix A\n## Quoted examples\n{first}\n",
        encoding="utf-8",
    )
    korean.write_text(
        f"다시 배우기\n참고문헌\n{level} 목록 안내\n별표가 있는 문헌을 포함했다.\n"
        "## 도서\n첫 문헌 번역\n둘째 문헌 번역\n"
        "## 추가 분석\n효과가 지속됐다.\n## 설문\n1. 얼마나 자주 읽습니까?\n"
        "부록 A\n## 인용 예시\n예시 번역\n",
        encoding="utf-8",
    )

    assert main(["hwpx", str(pdf), str(source), str(korean)]) == 0
    _, section = _parts(korean.with_suffix(".hwpx"))
    texts = [_text(p) for p in section.findall("{*}p")]
    if pdf_entries or heading == "Key sources":
        assert texts.count(first) == texts.count(second) == 1
        assert "문헌 번역" not in _text(section)
    else:
        assert first not in texts and second not in texts
        assert texts.count("첫 문헌 번역") == texts.count("둘째 문헌 번역") == 1
    assert "효과가 지속됐다." in texts
    assert "1. 얼마나 자주 읽습니까?" in texts
    assert "예시 번역" in texts


def test_numbered_entry_under_nested_heading_without_pdf_entries(
    inputs: tuple[Path, Path, Path],
) -> None:
    texts = _without_pdf_entries(
        inputs,
        "## Sources\n### Articles\n2. B. Second title.",
        "## 자료\n### 논문\n둘째 문헌 번역",
    )
    assert texts == ["자료", "논문", "둘째 문헌 번역"]


def test_flat_content_and_table_source_are_not_document_headings_or_citations(
    inputs: tuple[Path, Path, Path],
) -> None:
    pdf, source, korean = inputs
    source.write_text(
        "p.452\nLearning Again\nAbstract\nResults: The results continued.\n"
        "Keywords: Learning\nIntroduction\n1. Participants finished the survey.\n"
        "Appendix B lists the questionnaire.\n"
        "Table 1. Learning plan\nSource: https://example.org/table\n"
        "Source: https://example.org/paper\n",
        encoding="utf-8",
    )
    korean.write_text(
        "p.452\n다시 배우기\n초록\n결과: 연구가 이어졌다.\n키워드: 학습\n서론\n"
        "1. 참여자가 설문을 마쳤다.\n부록 B에 설문지를 실었다.\n"
        "표 1. 학습 계획\n출처: https://example.org/table\n"
        "출처: https://example.org/paper\n",
        encoding="utf-8",
    )
    assert main(["hwpx", str(pdf), str(source), str(korean)]) == 0
    header, section = _parts(korean.with_suffix(".hwpx"))
    style_names = {s.get("id"): s.get("name") for s in header.findall(".//{*}style")}
    bodies = {
        _text(p): style_names[p.get("styleIDRef")] for p in section.findall("{*}p")
    }
    assert bodies["결과: 연구가 이어졌다."] == "논문 초록·키워드"
    assert bodies["1. 참여자가 설문을 마쳤다."] == "논문 본문"
    assert bodies["부록 B에 설문지를 실었다."] == "논문 본문"
    assert bodies["주. https://example.org/table"] == "표 주"
    bibliography_box = _find(section, ".//{*}tbl[@rowCnt='1']")
    assert "https://example.org/table" not in _text(bibliography_box)
    assert "https://example.org/paper" in _text(bibliography_box)


@pytest.mark.parametrize("gloss", ["", "(study plan)"])
def test_caption_first_use(inputs: tuple[Path, Path, Path], gloss: str) -> None:
    pdf, source, korean = inputs
    source.write_text(
        "p.452\nLearning Again\nTable 1. Study plan\nWe follow a study plan.\n",
        encoding="utf-8",
    )
    korean.write_text(
        f"p.452\n다시 배우기\n표 1. 학습 계획{gloss}\n학습 계획을 따른다.\n",
        encoding="utf-8",
    )
    source.with_name("paper_terms.json").write_text(
        '[{"term":"study plan","translation":"학습 계획"}]',
        encoding="utf-8",
    )

    assert main(["hwpx", str(pdf), str(source), str(korean)]) == 0
    header, section = _parts(korean.with_suffix(".hwpx"))
    paras = {_text(p): p for p in section.findall("{*}p")}
    caption = paras["표 1. 학습 계획(study plan)"]
    annotation = next(
        r for r in caption.findall("{*}run") if _text(r) == "(study plan)"
    )
    char = annotation.attrib["charPrIDRef"]
    assert _find(header, f".//{{*}}charPr[@id='{char}']").attrib["height"] == "800"
    assert "학습 계획을 따른다." in paras
    assert _text(section).count("(study plan)") == 1


@pytest.mark.parametrize("gloss", ["", "(models)"])
def test_plural_first_use(inputs: tuple[Path, Path, Path], gloss: str) -> None:
    pdf, source, korean = inputs
    source.write_text(
        "p.452\nLearning Again\nWe compared models across classes.\n"
        "We chose one model for each class.\n",
        encoding="utf-8",
    )
    korean.write_text(
        f"p.452\n다시 배우기\n여러 학급에서 모델{gloss}을 비교했다.\n"
        "학급에 맞는 모델을 골랐다.\n",
        encoding="utf-8",
    )
    source.with_name("paper_terms.json").write_text(
        '[{"term":"model","translation":"모델"},{"term":"class","translation":"학급"}]',
        encoding="utf-8",
    )

    assert main(["hwpx", str(pdf), str(source), str(korean)]) == 0
    _, section = _parts(korean.with_suffix(".hwpx"))
    paragraphs = [_text(p) for p in section.findall("{*}p")]
    expected = gloss or "(model)"
    assert f"여러 학급(class)에서 모델{expected}을 비교했다." in paragraphs
    assert "학급에 맞는 모델을 골랐다." in paragraphs


@pytest.mark.parametrize("gloss", ["large language models, LLMs", "LLM"])
def test_plural_acronym_gloss(inputs: tuple[Path, Path, Path], gloss: str) -> None:
    pdf, source, korean = inputs
    source.write_text(
        "p.452\nLearning Again\nWe use large language models (LLMs).\n"
        "We train a large language model.\n",
        encoding="utf-8",
    )
    korean.write_text(
        f"p.452\n다시 배우기\n대규모 언어 모델({gloss})을 쓴다.\n"
        "대규모 언어 모델을 훈련한다.\n",
        encoding="utf-8",
    )
    source.with_name("paper_terms.json").write_text(
        '[{"term":"large language model","translation":"대규모 언어 모델"}]',
        encoding="utf-8",
    )

    assert main(["hwpx", str(pdf), str(source), str(korean)]) == 0
    _, section = _parts(korean.with_suffix(".hwpx"))
    paragraphs = [_text(p) for p in section.findall("{*}p")]
    assert f"대규모 언어 모델({gloss})을 쓴다." in paragraphs
    assert "대규모 언어 모델을 훈련한다." in paragraphs


@pytest.mark.parametrize(
    ("term", "translation", "abbr"),
    [
        ("problem-based learning", "문제 기반 학습", "PBL"),
        ("zone of proximal development", "근접 발달 영역", "ZPD"),
    ],
)
def test_supplied_acronym(
    inputs: tuple[Path, Path, Path], term: str, translation: str, abbr: str
) -> None:
    pdf, source, korean = inputs
    source.write_text(
        f"Learning Again\n{term.capitalize()} ({abbr}) is useful.\nWe use {term}.",
        encoding="utf-8",
    )
    first = f"{translation}({abbr})은 유용하다."
    later = f"{translation}을 활용한다."
    korean.write_text(f"다시 배우기\n{first}\n{later}", encoding="utf-8")
    source.with_name("paper_terms.json").write_text(
        json.dumps([{"term": term, "translation": translation}]), encoding="utf-8"
    )

    assert main(["hwpx", str(pdf), str(source), str(korean)]) == 0
    _, section = _parts(korean.with_suffix(".hwpx"))
    texts = [_text(p) for p in section.findall("{*}p")]
    assert first in texts
    assert later in texts


def test_mixed_case_name_gloss(inputs: tuple[Path, Path, Path]) -> None:
    pdf, source, korean = inputs
    source.write_text(
        "Learning Again\nThe Covid-19 pandemic\nCOVID-19 spread.\n", encoding="utf-8"
    )
    korean.write_text(
        "다시 배우기\n코로나19 대유행\n코로나19가 확산됐다.\n", encoding="utf-8"
    )
    source.with_name("paper_terms.json").write_text(
        '[{"term":"COVID-19","translation":"코로나19"}]', encoding="utf-8"
    )

    assert main(["hwpx", str(pdf), str(source), str(korean)]) == 0
    _, section = _parts(korean.with_suffix(".hwpx"))
    texts = [_text(p) for p in section.findall("{*}p")]
    assert "코로나19(COVID-19) 대유행" in texts
    assert "코로나19가 확산됐다." in texts


def test_pronoun_does_not_consume_acronym_gloss(
    inputs: tuple[Path, Path, Path],
) -> None:
    pdf, source, korean = inputs
    source.write_text(
        "Learning Again\nTell us about America.\nThe US economy grew.\n",
        encoding="utf-8",
    )
    korean.write_text(
        "다시 배우기\n우리에게 미국 이야기를 해 주세요.\n미국 경제가 성장했다.\n",
        encoding="utf-8",
    )
    source.with_name("paper_terms.json").write_text(
        '[{"term":"US","translation":"미국"}]', encoding="utf-8"
    )

    assert main(["hwpx", str(pdf), str(source), str(korean)]) == 0
    _, section = _parts(korean.with_suffix(".hwpx"))
    texts = [_text(p) for p in section.findall("{*}p")]
    assert "우리에게 미국 이야기를 해 주세요." in texts
    assert "미국(US) 경제가 성장했다." in texts


def test_exact_plural_term(inputs: tuple[Path, Path, Path]) -> None:
    pdf, source, korean = inputs
    source.write_text(
        "p.452\nLearning Again\nModels differ.\nA model works.\n", encoding="utf-8"
    )
    korean.write_text(
        "p.452\n다시 배우기\n모델이 다르다.\n모델이 작동한다.\n", encoding="utf-8"
    )
    source.with_name("paper_terms.json").write_text(
        '[{"term":"model","translation":"모델"},{"term":"models","translation":"모델"}]',
        encoding="utf-8",
    )

    assert main(["hwpx", str(pdf), str(source), str(korean)]) == 0
    _, section = _parts(korean.with_suffix(".hwpx"))
    assert "모델(models)이 다르다." in _text(section)
    assert "모델(model)이 작동한다." in _text(section)


def test_annotations_skip_a_term_inside_a_longer_korean_word(
    inputs: tuple[Path, Path, Path],
) -> None:
    pdf, source, korean = inputs
    source.write_text(
        "p.452\nLearning Again\nLearning students read.\nThey do learning.\n",
        encoding="utf-8",
    )
    korean.write_text(
        "p.452\n다시 배우기\n학습자는 읽는다.\n학습을 한다.\n",
        encoding="utf-8",
    )
    source.with_name("paper_terms.json").write_text(
        '[{"term":"learning","translation":"학습"}]', encoding="utf-8"
    )
    assert main(["hwpx", str(pdf), str(source), str(korean)]) == 0
    _, section = _parts(korean.with_suffix(".hwpx"))
    assert "학습자는 읽는다." in _text(section)
    assert "학습(learning)을 한다." in _text(section)


@pytest.mark.parametrize("continuation", ["Table 1 (continued).", ""])
def test_extracts_consecutive_table_grids_and_keeps_the_cover_title(
    inputs: tuple[Path, Path, Path], tmp_path: Path, continuation: str
) -> None:
    pdf, source, korean = inputs
    _pdf(pdf, second_page=continuation, metadata_title=False)
    tables = tmp_path / "tables.json"
    assert main(["hwpx-tables", str(pdf), "-o", str(tables)]) == 0
    entries = json.loads(tables.read_text())
    assert entries["1"]["rows"] == [["Step", "Action"], ["1", "Learn"], ["2", "Apply"]]
    if continuation:
        for path, caption in ((source, continuation), (korean, "표 1 (계속).")):
            text = path.read_text(encoding="utf-8")
            path.write_text(f"{text}p.453\n{caption}\n", encoding="utf-8")
    assert main(["hwpx", str(pdf), str(source), str(korean)]) == 0
    _, section = _parts(korean.with_suffix(".hwpx"))
    (merged_table,) = section.findall(".//{*}tbl[@repeatHeader='1']")
    assert merged_table.get("rowCnt") == "3"
    bibliography_box = _find(section, ".//{*}tbl[@rowCnt='1']")
    assert "원제  Learning Again" in _text(bibliography_box)
    assert "This is not the title" not in _text(bibliography_box)


@pytest.mark.parametrize("with_prose", [False, True])
def test_continuation_page_marker_tracks_visible_content(
    inputs: tuple[Path, Path, Path], *, with_prose: bool
) -> None:
    pdf, source, korean = inputs
    _pdf(pdf, second_page="Table 1 (continued).")
    for path, caption, prose in (
        (source, "Table 1 (continued).", "The study continued."),
        (korean, "표 1 (계속).", "연구가 이어졌다."),
    ):
        text = path.read_text(encoding="utf-8") + f"p.453\n{caption}\n"
        path.write_text(text + (prose if with_prose else ""), encoding="utf-8")
    original = source.read_bytes(), korean.read_bytes()

    assert main(["hwpx", str(pdf), str(source), str(korean)]) == 0

    assert (source.read_bytes(), korean.read_bytes()) == original
    _, section = _parts(korean.with_suffix(".hwpx"))
    texts = [_text(p) for p in section.findall("{*}p")]
    assert "[p.452]" in texts
    assert "참고문헌" in texts
    assert "표 1 (계속)." not in texts
    if with_prose:
        assert texts[texts.index("[p.453]") + 1] == "연구가 이어졌다."
    else:
        assert "[p.453]" not in texts


@pytest.mark.parametrize(
    ("first_note", "expected"),
    [
        ("", "주. 모든 단계."),
        ("모든 단계.", "주. 모든 단계."),
        ("첫 단계.", "주. 첫 단계. 모든 단계."),
    ],
)
def test_continued_table_notes(tmp_path: Path, first_note: str, expected: str) -> None:
    pdf = tmp_path / "paper.pdf"
    original = "First part." if first_note == "첫 단계." else "All steps."
    _pages_pdf(
        pdf,
        "BT /F1 20 Tf 50 742 Td (Learning Again) Tj ET\n"
        + _caption(50, 590, "Table 1. Plan")
        + _boxed_grid(50, 600, 550, 760, "Step Action 1 Learn")
        + (_caption(50, 775, f"Note. {original}") if first_note else ""),
        _caption(50, 90, "Table 1 (continued).")
        + _boxed_grid(50, 100, 550, 300, "Step Action 2 Apply")
        + _caption(50, 315, "Note. All steps."),
    )
    source = tmp_path / "paper_en.txt"
    korean = tmp_path / "paper_ko.txt"
    source.write_text(
        "p.1\nLearning Again\nTable 1. Plan\n"
        + (f"Note. {original}\n" if first_note else "")
        + "p.2\nTable 1 (continued).\nNote. All steps.\n",
        encoding="utf-8",
    )
    korean.write_text(
        "p.1\n다시 배우기\n표 1. 계획\n"
        + (f"주. {first_note}\n" if first_note else "")
        + "p.2\n표 1 (계속).\n주. 모든 단계.\n",
        encoding="utf-8",
    )

    command = ["hwpx", str(pdf), str(source), str(korean)]
    if first_note:
        tables = tmp_path / "tables.json"
        assert main(["hwpx-tables", str(pdf), "-o", str(tables)]) == 0
        command.extend(["--tables", str(tables)])

    assert main(command) == 0

    _, section = _parts(korean.with_suffix(".hwpx"))
    texts = [_text(p) for p in section.findall("{*}p")]
    assert texts[texts.index("표 1. 계획") + 2 :] == [expected]


@pytest.mark.parametrize("note", ["", "실제 주"])
def test_empty_note_fallback(inputs: tuple[Path, Path, Path], note: str) -> None:
    pdf, source, korean = inputs
    source.write_text("Learning Again\nTable 1. Plan\nNote.", encoding="utf-8")
    korean.write_text("다시 배우기\n표 1. 계획\n주.", encoding="utf-8")
    tables = pdf.with_suffix(".json")
    tables.write_text(
        json.dumps({"1": {"rows": [["단계", "활동"], ["1", "학습"]], "note": note}}),
        encoding="utf-8",
    )
    command = ["hwpx", str(pdf), str(source), str(korean), "--tables", str(tables)]
    assert main(command) == 0
    _, section = _parts(korean.with_suffix(".hwpx"))
    texts = [_text(p) for p in section.findall("{*}p")]
    expected = note or "Source note. This note continues."
    assert texts[texts.index("표 1. 계획") + 2] == f"주. {expected}"


def test_merged_note_gloss(tmp_path: Path) -> None:
    pdf = tmp_path / "paper.pdf"
    _one_page_pdf(pdf, _caption(50, 100, "Learning Again"))
    source = tmp_path / "paper_en.txt"
    korean = tmp_path / "paper_ko.txt"
    source.write_text(
        "p.1\nLearning Again\nTable 1. Plan\np.2\nTable 1 (continued).\n"
        "Note. Unlearning precedes learning.\nUnlearning continues.",
        encoding="utf-8",
    )
    korean.write_text(
        "p.1\n다시 배우기\n표 1. 계획\np.2\n표 1 (계속).\n"
        "주. 언러닝이 학습에 앞선다.\n언러닝은 계속된다.",
        encoding="utf-8",
    )
    source.with_name("paper_terms.json").write_text(
        '[{"term":"unlearning","translation":"언러닝"}]', encoding="utf-8"
    )
    tables = tmp_path / "tables.json"
    tables.write_text('{"1":{"rows":[["단계"]],"note":""}}', encoding="utf-8")

    assert (
        main(["hwpx", str(pdf), str(source), str(korean), "--tables", str(tables)]) == 0
    )
    _, section = _parts(korean.with_suffix(".hwpx"))
    texts = [_text(p) for p in section.findall("{*}p")]
    assert texts[texts.index("표 1. 계획") + 1 :] == [
        "단계",
        "주. 언러닝(unlearning)이 학습에 앞선다.",
        "[p.2]",
        "언러닝은 계속된다.",
    ]


@pytest.mark.parametrize("continued", [False, True])
@pytest.mark.parametrize("with_prose", [False, True])
def test_consecutive_notes_on_table_parts(
    inputs: tuple[Path, Path, Path], *, continued: bool, with_prose: bool
) -> None:
    pdf, source, korean = inputs
    if continued:
        _pdf(pdf, second_page="Table 1 (continued).")
    source.write_text(
        source.read_text(encoding="utf-8")
        + "Source: Kim.\n"
        + (
            "p.453\nTable 1 (continued).\nNote. All steps.\nSource: Lee.\n"
            if continued
            else ""
        )
        + ("More prose." if with_prose else ""),
        encoding="utf-8",
    )
    korean.write_text(
        korean.read_text(encoding="utf-8")
        + "출처: Kim.\n"
        + ("p.453\n표 1 (계속).\n주. 모든 단계.\n출처: Lee.\n" if continued else "")
        + ("이어지는 본문." if with_prose else ""),
        encoding="utf-8",
    )

    assert main(["hwpx", str(pdf), str(source), str(korean)]) == 0

    _, section = _parts(korean.with_suffix(".hwpx"))
    texts = [_text(p) for p in section.findall("{*}p")]
    after = texts[texts.index("표 1. 학습 계획") + 2 : texts.index("참고문헌")]
    expected = ["주. 표의 출처. 출처: Kim."]
    if continued:
        expected[0] += " 주. 모든 단계. 출처: Lee."
    if with_prose:
        if continued:
            expected.append("[p.453]")
        expected.append("이어지는 본문.")
    assert after == expected


def test_cli_returns_a_readable_error_for_malformed_pdfs(
    inputs: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    pdf, source, korean = inputs
    pdf.write_bytes(b"%PDF-1.4\n% no trailer")
    assert main(["hwpx-tables", str(pdf)]) == 1
    assert "PDF 표 추출 실패" in capsys.readouterr().out
    assert main(["hwpx", str(pdf), str(source), str(korean)]) == 1
    assert "HWPX 저장 실패" in capsys.readouterr().out
    assert not korean.with_suffix(".hwpx").exists()


def test_export_names_a_tables_file_that_is_not_utf8(
    inputs: tuple[Path, Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pdf, source, korean = inputs
    tables = tmp_path / "t.json"
    tables.write_bytes('{"1": {"rows": [["단계"]]}}'.encode("cp949"))
    command = ["hwpx", str(pdf), str(source), str(korean), "--tables", str(tables)]
    assert main(command) == 1
    output = _squeezed(capsys.readouterr().out)
    assert _squeezed(f"UTF-8 텍스트 파일이 아닙니다: {tables}") in output
    assert not korean.with_suffix(".hwpx").exists()


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (PDFValueError("bad value"), "bad value"),
        (PSEOF("Unexpected EOF"), "Unexpected EOF"),
        (MalformedPDFException("bad page box"), "bad page box"),
        (PdfminerException(PDFPasswordIncorrect()), "PDFPasswordIncorrect"),
    ],
)
def test_read_paper_pdf_reports_library_errors_as_value_errors(
    tmp_path: Path, error: Exception, message: str
) -> None:
    pdf = tmp_path / "paper.pdf"
    _pdf(pdf)
    with (
        patch("pdfplumber.page.Page.extract_text_lines", side_effect=error),
        pytest.raises(ValueError, match=f"^{message}$") as caught,
    ):
        read_paper_pdf(pdf)
    assert type(caught.value) is ValueError
    assert caught.value.__cause__ is error


@pytest.mark.parametrize("attribution", [False, True])
def test_keeps_paper_citation_after_the_last_table_note(
    inputs: tuple[Path, Path, Path], *, attribution: bool
) -> None:
    pdf, source, korean = inputs
    source.write_text(
        source.read_text(encoding="utf-8")
        + ("Source. Lee.\n" if attribution else "")
        + "© 2025 https://example.org/paper\n",
        encoding="utf-8",
    )
    korean.write_text(
        korean.read_text(encoding="utf-8")
        + ("출처. Lee.\n" if attribution else "")
        + "출처: https://example.org/paper\n",
        encoding="utf-8",
    )
    assert main(["hwpx", str(pdf), str(source), str(korean)]) == 0
    _, section = _parts(korean.with_suffix(".hwpx"))
    expected = "주. 표의 출처." + (" 출처. Lee." if attribution else "")
    assert expected in [_text(p) for p in section.findall("{*}p")]
    bibliography_box = _find(section, ".//{*}tbl[@rowCnt='1']")
    assert "https://example.org/paper" in _text(bibliography_box)
    assert _text(list(section)[-1]) == "출처: https://example.org/paper"


def test_keeps_original_references_before_translated_table_and_figure_captions(
    inputs: tuple[Path, Path, Path],
) -> None:
    pdf, source, korean = inputs
    source.write_text(
        "p.452\nLearning Again\nReferences\nExample, J. (2020). Learning to learn.\n"
        "Table 1. Learning plan\nNote. Source note.\nFigure 1. Learning model\n",
        encoding="utf-8",
    )
    korean.write_text(
        "p.452\n다시 배우기\n참고문헌\n예시 번역\n표 1. 학습 계획\n주. 주석.\n"
        "그림 1. 학습 모델\n",
        encoding="utf-8",
    )
    assert main(["hwpx", str(pdf), str(source), str(korean)]) == 0
    _, section = _parts(korean.with_suffix(".hwpx"))
    full = _text(section)
    assert full.index("[2] Other, P. Work in progress.") < full.index("표 1. 학습 계획")
    assert full.index("표 1. 학습 계획") < full.index("그림 1. 학습 모델")


@pytest.mark.parametrize(
    ("label", "number"),
    [
        ("Figure 3-1", "3-1"),
        ("Figure 3\u20131", "3\u20131"),
        ("Figure 3.1", "3.1"),
        ("Fig.1", "1"),
    ],
)
def test_figure_after_references(tmp_path: Path, label: str, number: str) -> None:
    pdf = tmp_path / "paper.pdf"
    source = tmp_path / "paper_en.txt"
    korean = tmp_path / "paper_ko.txt"
    _pages_pdf(
        pdf,
        _tagged_page(
            (54, 750, "Learning Again"),
            (54, 700, "References"),
            (54, 680, "1. A. First (2001). What"),
            (54, 660, f"{label} shows."),
            (54, 640, "2. B. Second (2010). Review."),
            (54, 610, f"{label}. Scores"),
        ),
    )
    source.write_text(
        f"p.1\nLearning Again\nReferences\n{label}. Scores\n", encoding="utf-8"
    )
    korean.write_text(
        f"p.1\n다시 배우기\n참고문헌\n그림 {number}. 점수\n", encoding="utf-8"
    )

    assert main(["hwpx", str(pdf), str(source), str(korean)]) == 0
    _, section = _parts(korean.with_suffix(".hwpx"))
    assert [_text(p) for p in section.findall("{*}p")][-3:] == [
        f"1. A. First (2001). What {label} shows.",
        "2. B. Second (2010). Review.",
        f"그림 {number}. 점수",
    ]


def test_heading_levels_infers_groups_when_all_headings_share_one_font():
    group = "DE LA FORMACION INICIAL AL CURSO VITAL"
    leaf = "UNA VIDA MAS LARGA"
    other = "OTRA SECCION"
    lone = "SECCION SUELTA"
    headings = {text_key(h): 2 for h in (group, leaf, other, lone)}
    sources = [
        "15.1. Primera parte",
        group,
        "p.3",
        leaf,
        "Body text.",
        other,
        "More body.",
        "15.2. Segunda parte",
        lone,
        "Body again.",
        "## Marked heading",
    ]

    assert heading_levels(sources, "15", headings) == [1, 2, 0, 3, 0, 3, 0, 1, 2, 0, 2]


def test_heading_levels_keeps_levels_when_the_pdf_gives_more_than_one():
    headings = {text_key("Group"): 1, text_key("Leaf"): 2}

    assert heading_levels(["Group", "Leaf", "Body."], "", headings) == [1, 2, 0]


def test_read_paper_pdf_records_table_grid_boxes(tmp_path: Path):
    pdf = tmp_path / "paper.pdf"
    _pdf(pdf)

    boxes = read_paper_pdf(pdf).table_boxes

    assert list(boxes) == [1]
    assert [round(v) for v in boxes[1][0]] == [54, 338, 354, 392]


@pytest.mark.skipif(shutil.which("pdftotext") is None, reason="needs poppler")
def test_extract_drops_table_cells_but_keeps_caption_and_note(tmp_path: Path):
    pdf = tmp_path / "paper.pdf"
    out = tmp_path / "paper_en.txt"
    _pdf(pdf)

    assert main(["extract", str(pdf), "-o", str(out)]) == 0

    blocks = out.read_text(encoding="utf-8").split("\n\n")
    assert any("Table 1. Learning plan" in block for block in blocks)
    assert any("Note. Source note." in block for block in blocks)
    assert not any("Action" in block or "Step" in block for block in blocks)


def test_heading_levels_ignore_front_matter_before_the_first_level_one_heading():
    names = ("A Bold Title", "Abstract", "Literature Review", "Motivation")
    headings = {text_key(h): 2 for h in names}
    sources = [
        "A Bold Title",
        "Abstract",
        "Summary.",
        "Literature Review",
        "Motivation",
        "Body.",
        "Method",
    ]

    assert heading_levels(sources, "", headings) == [2, 2, 0, 2, 2, 0, 1]


def test_heading_levels_keep_tagged_levels():
    headings = {text_key("Group"): 2, text_key("Leaf"): 2}
    sources = ["Introduction", "Group", "Leaf", "Body."]

    assert heading_levels(sources, "", headings, tagged=True) == [1, 2, 2, 0]


def _pages_pdf(
    path: Path,
    *streams: str,
    structure: tuple[str, ...] = (),
    font: str = "Helvetica",
) -> None:
    """Write one page per stream; the first structure object is the tag tree root."""
    first = 4  # object number of the first page; each page is followed by its stream
    kids = " ".join(f"{first + 2 * index} 0 R" for index in range(len(streams)))
    root = f"/StructTreeRoot {first + 2 * len(streams)} 0 R " if structure else ""
    elements = [
        f"<< /Type /Catalog /Pages 2 0 R {root}>>".encode(),
        f"<< /Type /Pages /Kids [{kids}] /Count {len(streams)} >>".encode(),
        f"<< /Type /Font /Subtype /Type1 /BaseFont /{font} >>".encode(),
    ]
    for index, content in enumerate(streams):
        stream = content.replace("\u2013", r"\261")  # Helvetica StandardEncoding
        elements += [
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            b"/Resources << /Font << /F1 3 0 R >> >> "
            + f"/Contents {first + 2 * index + 1} 0 R >>".encode(),
            f"<< /Length {len(stream)} >>\nstream\n{stream}endstream".encode(),
        ]
    elements += [obj.encode() for obj in structure]
    pdf = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, obj in enumerate(elements, 1):
        offsets.append(len(pdf))
        pdf += f"{index} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(pdf)
    pdf += f"xref\n0 {len(elements) + 1}\n0000000000 65535 f \n".encode()
    pdf += b"".join(f"{offset:010} 00000 n \n".encode() for offset in offsets)
    pdf += f"trailer\n<< /Size {len(elements) + 1} /Root 1 0 R >>\n".encode()
    pdf += f"startxref\n{xref}\n%%EOF\n".encode()
    path.write_bytes(pdf)


def _one_page_pdf(path: Path, stream: str) -> None:
    _pages_pdf(path, stream)


_TAGGED_LINES = "".join(
    f"/{tag} << /MCID {mcid} >> BDC BT /F1 12 Tf 54 {y} Td ({text}) Tj ET EMC\n"
    for mcid, (tag, y, text) in enumerate(
        [
            ("H3", 740, "Small steps"),
            ("H1", 700, "References"),
            ("P", 680, "Example, J. Learning"),
            ("P", 660, "to learn. Example Press."),
        ]
    )
)


def test_reads_a_structure_tree_without_children_as_untagged(tmp_path: Path):
    pdf = tmp_path / "paper.pdf"
    _pages_pdf(pdf, _TAGGED_LINES, structure=("<< /Type /StructTreeRoot >>",))
    untagged = tmp_path / "untagged.pdf"
    _pages_pdf(untagged, _TAGGED_LINES)

    paper = read_paper_pdf(pdf)

    assert paper == read_paper_pdf(untagged)
    assert not paper.tagged_headings


def test_reads_tags_whose_attributes_point_back_into_the_file(tmp_path: Path):
    pdf = tmp_path / "paper.pdf"
    _pages_pdf(
        pdf,
        _TAGGED_LINES,
        structure=(
            "<< /Type /StructTreeRoot /K [7 0 R 8 0 R] >>",
            "<< /S /H1 /P 6 0 R /Pg 4 0 R /K 1 >>",
            "<< /S /P /P 6 0 R /Pg 4 0 R /K [2 3] /A << /O /Layout /Ref 4 0 R >> >>",
        ),
    )

    (reference,) = read_paper_pdf(pdf).references
    assert text_key(reference) == text_key(
        "Example, J. Learning to learn. Example Press."
    )


def test_reads_a_structure_tree_that_contains_itself(tmp_path: Path):
    pdf = tmp_path / "paper.pdf"
    _pages_pdf(
        pdf,
        _TAGGED_LINES,
        structure=(
            "<< /Type /StructTreeRoot /K 7 0 R >>",
            "[<< /S /Div /K 7 0 R >> 8 0 R 9 0 R]",
            "<< /S /H1 /P 6 0 R /Pg 4 0 R /K [1 8 0 R] >>",
            "<< /S /P /P 6 0 R /Pg 4 0 R /K [2 3] >>",
        ),
    )

    assert len(read_paper_pdf(pdf).references) == 1


def test_reads_headings_and_references_from_the_structure_tree(tmp_path: Path):
    pdf = tmp_path / "paper.pdf"
    _pages_pdf(
        pdf,
        _TAGGED_LINES,
        structure=(
            "<< /Type /StructTreeRoot /K [7 0 R 8 0 R 9 0 R] >>",
            "<< /S /H3 /P 6 0 R /Pg 4 0 R /K 0 >>",
            "<< /S /H1 /P 6 0 R /Pg 4 0 R /K 1 >>",
            "<< /S /P /P 6 0 R /Pg 4 0 R /K [2 3] >>",
        ),
    )

    paper = read_paper_pdf(pdf)

    assert paper.tagged_headings
    assert paper.headings == {text_key("Small steps"): 3, text_key("References"): 1}
    (reference,) = paper.references
    assert text_key(reference) == text_key(
        "Example, J. Learning to learn. Example Press."
    )


def _tagged_page(*lines: tuple[int, int, str]) -> str:
    return "".join(
        f"/Span << /MCID {mcid} >> BDC BT /F1 10 Tf {x} {y} Td ({text}) Tj ET EMC\n"
        for mcid, (x, y, text) in enumerate(lines)
    )


@pytest.mark.parametrize("end_tag", ["/Pg 6 0 R /K 8", ""])
def test_reads_references_tagged_as_a_list_inside_a_paragraph(
    tmp_path: Path, end_tag: str
):
    pdf = tmp_path / "paper.pdf"
    # The second column starts above the heading, so only the tag tree has the order.
    # The tree also holds a caption of page 1 and a running title after the heading.
    _pages_pdf(
        pdf,
        _tagged_page((54, 700, "Table 1. Scores")),
        _tagged_page(
            (54, 300, "References"),
            (54, 280, "1."),
            (70, 280, "A. First, Left Column 1 (2001): 1."),
            (54, 100, "2."),
            (70, 100, "B. Second, Both"),
            (320, 740, "Columns 2 (2002): 2."),
            (320, 720, "3."),
            (336, 720, "C. Third, Right Column 3 (2003): 3."),
            (320, 250, "Supporting Information"),
            (320, 230, "Additional files are online."),
            (54, 760, "Running title"),
        ),
        structure=(
            "<< /Type /StructTreeRoot "
            "/K [9 0 R 10 0 R 11 0 R 12 0 R 13 0 R 14 0 R 15 0 R] >>",
            "<< /S /H2 /P 8 0 R /Pg 6 0 R /K 0 >>",
            "<< /S /P /P 8 0 R /Pg 6 0 R /K [16 0 R 17 0 R] >>",
            "<< /S /P /P 8 0 R /Pg 4 0 R /K 0 >>",
            "<< /S /P /P 8 0 R /Pg 6 0 R /K 10 >>",
            "<< /S /P /P 8 0 R /Pg 6 0 R /K 18 0 R >>",
            f"<< /S /H2 /P 8 0 R {end_tag} >>",
            "<< /S /P /P 8 0 R /Pg 6 0 R /K 9 >>",
            "<< /S /L /P 10 0 R /K 19 0 R >>",
            "<< /S /L /P 10 0 R /K 20 0 R >>",
            "<< /S /L /P 13 0 R /K 21 0 R >>",
            "<< /S /LI /P 16 0 R /K [22 0 R 23 0 R] >>",
            "<< /S /LI /P 17 0 R /K [24 0 R 25 0 R] >>",
            "<< /S /LI /P 18 0 R /K [26 0 R 27 0 R] >>",
            "<< /S /Lbl /P 19 0 R /Pg 6 0 R /K 1 >>",
            "<< /S /LBody /P 19 0 R /Pg 6 0 R /K 2 >>",
            "<< /S /Lbl /P 20 0 R /Pg 6 0 R /K 3 >>",
            "<< /S /LBody /P 20 0 R /Pg 6 0 R /K [4 5] >>",
            "<< /S /Lbl /P 21 0 R /Pg 6 0 R /K 6 >>",
            "<< /S /LBody /P 21 0 R /Pg 6 0 R /K 7 >>",
        ),
    )

    assert [text_key(entry) for entry in read_paper_pdf(pdf).references] == [
        text_key("1. A. First, Left Column 1 (2001): 1."),
        text_key("2. B. Second, Both Columns 2 (2002): 2."),
        text_key("3. C. Third, Right Column 3 (2003): 3."),
    ]


def test_reads_tagged_text_from_the_page_its_reference_names(tmp_path: Path):
    pdf = tmp_path / "paper.pdf"
    # The last tag starts on page 1, but its content is on page 2.
    _pages_pdf(
        pdf,
        _tagged_page((54, 720, "Title"), (54, 700, "Text."), (54, 680, "More text.")),
        _tagged_page(
            (54, 700, "References"),
            (54, 680, "1. A. First (2001): 1."),
            (54, 660, "2. B. Second (2002): 2."),
        ),
        structure=(
            "<< /Type /StructTreeRoot /K [9 0 R 10 0 R 11 0 R] >>",
            "<< /S /H2 /P 8 0 R /Pg 6 0 R /K 0 >>",
            "<< /S /P /P 8 0 R /Pg 6 0 R /K 1 >>",
            "<< /S /P /P 8 0 R /Pg 4 0 R /K << /Type /MCR /Pg 6 0 R /MCID 2 >> >>",
        ),
    )

    assert [text_key(entry) for entry in read_paper_pdf(pdf).references] == [
        text_key("1. A. First (2001): 1."),
        text_key("2. B. Second (2002): 2."),
    ]


def test_reads_references_tagged_as_list_item_without_a_role_map(tmp_path: Path):
    pdf = tmp_path / "paper.pdf"
    _pages_pdf(
        pdf,
        _tagged_page(
            (54, 700, "References"),
            (54, 680, "1."),
            (70, 680, "A. First (2001): 1."),
            (320, 680, "Text of the article."),
        ),
        structure=(
            "<< /Type /StructTreeRoot /K [7 0 R 8 0 R] >>",
            "<< /S /H1 /P 6 0 R /Pg 4 0 R /K 0 >>",
            "<< /S /ListItem /P 6 0 R /K [9 0 R 10 0 R] >>",
            "<< /S /ListLabel /P 8 0 R /Pg 4 0 R /K 1 >>",
            "<< /S /ListBody /P 8 0 R /Pg 4 0 R /K 2 >>",
        ),
    )

    (reference,) = read_paper_pdf(pdf).references
    assert text_key(reference) == text_key("1. A. First (2001): 1.")


def test_keeps_text_beside_a_list_inside_a_paragraph(tmp_path: Path):
    pdf = tmp_path / "paper.pdf"
    _pages_pdf(
        pdf,
        _tagged_page(
            (54, 700, "References"),
            (54, 680, "1. A. First (2001): 1."),
            (54, 660, "2. B. Second (2002): 2."),
        ),
        structure=(
            "<< /Type /StructTreeRoot /K [7 0 R 8 0 R] >>",
            "<< /S /H2 /P 6 0 R /Pg 4 0 R /K 0 >>",
            "<< /S /P /P 6 0 R /Pg 4 0 R /K [9 0 R 10 0 R] >>",
            "<< /S /Span /P 8 0 R /Pg 4 0 R /K 1 >>",
            "<< /S /L /P 8 0 R /K 11 0 R >>",
            "<< /S /LI /P 10 0 R /Pg 4 0 R /K 2 >>",
        ),
    )

    assert [text_key(entry) for entry in read_paper_pdf(pdf).references] == [
        text_key("1. A. First (2001): 1."),
        text_key("2. B. Second (2002): 2."),
    ]


@pytest.mark.parametrize("heading", [54, 270], ids=["left", "center"])
def test_reads_both_columns_between_headings_across_them(tmp_path: Path, heading: int):
    pdf = tmp_path / "paper.pdf"
    entries = [f"{n}. A. Author, A Title of Work (200{n}): {n}." for n in range(1, 6)]
    places = [(54, 680), (54, 660), (320, 680), (320, 660), (320, 640)]
    _pages_pdf(
        pdf,
        _tagged_page(
            (heading, 700, "References"),
            *((x, y, text) for (x, y), text in zip(places, entries, strict=True)),
            (270, 600, "Appendix"),
        ),
        structure=(
            "<< /Type /StructTreeRoot /K [7 0 R 8 0 R 9 0 R 10 0 R 11 0 R 12 0 R] >>",
            "<< /S /H2 /P 6 0 R /Pg 4 0 R /K 0 >>",
            *(f"<< /S /P /P 6 0 R /Pg 4 0 R /K {n} >>" for n in range(1, 6)),
        ),
    )

    assert [text_key(entry) for entry in read_paper_pdf(pdf).references] == [
        text_key(entry) for entry in entries
    ]


def test_running_title_on_a_one_column_page_is_not_a_reference(tmp_path: Path):
    pdf = tmp_path / "paper.pdf"
    body = "Some text of the article body."
    _pages_pdf(
        pdf,
        _tagged_page(*((x, y, body) for x in (54, 320) for y in (700, 680, 660))),
        _tagged_page(
            (54, 700, "References"),
            (54, 680, "1. A. First (2001): 1."),
            (320, 740, "Running title of the bibliography"),
        ),
        structure=(
            "<< /Type /StructTreeRoot /K [9 0 R 10 0 R 11 0 R] >>",
            "<< /S /H2 /P 8 0 R /Pg 6 0 R /K 0 >>",
            "<< /S /P /P 8 0 R /Pg 6 0 R /K 1 >>",
            "<< /S /P /P 8 0 R /Pg 6 0 R /K 2 >>",
        ),
    )

    (reference,) = read_paper_pdf(pdf).references
    assert text_key(reference) == text_key("1. A. First (2001): 1.")


def test_caption_beside_the_references_is_not_part_of_them(tmp_path: Path):
    pdf = tmp_path / "paper.pdf"
    _pages_pdf(
        pdf,
        _tagged_page(
            (54, 700, "References"),
            (54, 680, "1. A. First (2001): 1."),
            (320, 680, "Figure 2. Scores"),
            (54, 660, "2. B. Second (2002): 2."),
        ),
        structure=(
            "<< /Type /StructTreeRoot /K [7 0 R 8 0 R 9 0 R 10 0 R] >>",
            "<< /S /H2 /P 6 0 R /Pg 4 0 R /K 0 >>",
            "<< /S /P /P 6 0 R /Pg 4 0 R /K 1 >>",
            "<< /S /P /P 6 0 R /Pg 4 0 R /K 2 >>",
            "<< /S /P /P 6 0 R /Pg 4 0 R /K 3 >>",
        ),
    )

    assert [text_key(entry) for entry in read_paper_pdf(pdf).references] == [
        text_key("1. A. First (2001): 1."),
        text_key("2. B. Second (2002): 2."),
    ]


@pytest.mark.parametrize(
    ("indent", "end"),
    [(54, 54), (54, 270), (120, 54)],
    ids=["left", "center", "indent"],
)
def test_references_end_at_a_heading_without_a_tag(
    tmp_path: Path, indent: int, end: int
):
    pdf = tmp_path / "paper.pdf"
    _pages_pdf(
        pdf,
        _tagged_page(
            (54, 700, "References"),
            (indent, 680, "1. A. First (2001): 1."),
            (end, 640, "Appendix"),
            (54, 620, "Text of the appendix."),
        ),
        structure=(
            "<< /Type /StructTreeRoot /K [7 0 R 8 0 R 9 0 R] >>",
            "<< /S /H2 /P 6 0 R /Pg 4 0 R /K 0 >>",
            "<< /S /P /P 6 0 R /Pg 4 0 R /K 1 >>",
            "<< /S /P /P 6 0 R /Pg 4 0 R /K 3 >>",
        ),
    )

    (reference,) = read_paper_pdf(pdf).references
    assert text_key(reference) == text_key("1. A. First (2001): 1.")


def test_references_do_not_start_at_a_tagged_contents_entry(tmp_path: Path):
    pdf = tmp_path / "paper.pdf"
    _pages_pdf(
        pdf,
        _tagged_page((54, 700, "References"), (54, 660, "Text of the article.")),
        _tagged_page((54, 700, "References"), (54, 680, "1. A. First (2001): 1.")),
        structure=(
            "<< /Type /StructTreeRoot /K [9 0 R 10 0 R 11 0 R] >>",
            "<< /S /P /P 8 0 R /Pg 4 0 R /K 0 >>",
            "<< /S /P /P 8 0 R /Pg 4 0 R /K 1 >>",
            "<< /S /P /P 8 0 R /Pg 6 0 R /K 1 >>",
        ),
    )

    (reference,) = read_paper_pdf(pdf).references
    assert text_key(reference) == text_key("1. A. First (2001): 1.")


def _references(path: Path, *pages: str, structure: tuple[str, ...] = ()) -> list[str]:
    pdf = path / "paper.pdf"
    _pages_pdf(pdf, *pages, structure=structure)
    return [text_key(entry) for entry in read_paper_pdf(pdf).references]


def test_untagged_references_before_tagged_note(tmp_path: Path):
    references = _references(
        tmp_path,
        _tagged_page(
            (54, 700, "References"),
            (54, 680, "1. A. First title."),
            (54, 40, "Journal footer"),
            (54, 810, "Running title"),
        ),
        _tagged_page(
            (54, 700, "2. B. Second title."),
            (54, 680, "Publisher note"),
            (54, 660, "Submit your manuscript here."),
            (54, 810, "Running title"),
        ),
        structure=(
            "<< /Type /StructTreeRoot /K [9 0 R 10 0 R 11 0 R 12 0 R] >>",
            "<< /S /H2 /P 8 0 R /Pg 4 0 R /K 0 >>",
            "<< /S /P /P 8 0 R /Pg 4 0 R /K 2 >>",
            "<< /S /P /P 8 0 R /Pg 6 0 R /K 3 >>",
            "<< /S /P /P 8 0 R /Pg 6 0 R /K [1 2] >>",
        ),
    )

    assert references == [
        text_key("1. A. First title."),
        text_key("2. B. Second title."),
    ]


def test_untagged_references_before_tagged_note_heading(tmp_path: Path):
    references = _references(
        tmp_path,
        _tagged_page(
            (54, 700, "References"),
            (54, 680, "1. A. First title."),
            (54, 660, "2. B. Second title."),
            (54, 620, "Publisher note"),
            (54, 600, "Springer Nature remains neutral."),
        ),
        structure=(
            "<< /Type /StructTreeRoot /K [7 0 R 8 0 R 9 0 R] >>",
            "<< /S /H2 /P 6 0 R /Pg 4 0 R /K 0 >>",
            "<< /S /H2 /P 6 0 R /Pg 4 0 R /K 3 >>",
            "<< /S /P /P 6 0 R /Pg 4 0 R /K 4 >>",
        ),
    )

    assert references == [
        text_key("1. A. First title."),
        text_key("2. B. Second title."),
    ]


def test_running_header_tagged_as_a_heading_keeps_the_references(tmp_path: Path):
    references = _references(
        tmp_path,
        _tagged_page(
            (54, 810, "Running title"),
            (54, 700, "References"),
            (54, 680, "1. A. First title."),
        ),
        _tagged_page(
            (54, 810, "Running title"),
            (54, 700, "2. B. Second title."),
            (54, 660, "Publisher note"),
            (54, 640, "Springer Nature remains neutral."),
        ),
        structure=(
            "<< /Type /StructTreeRoot /K [9 0 R 10 0 R 11 0 R 12 0 R] >>",
            "<< /S /H2 /P 8 0 R /Pg 4 0 R /K 1 >>",
            "<< /S /H2 /P 8 0 R /Pg 6 0 R /K 0 >>",
            "<< /S /H2 /P 8 0 R /Pg 6 0 R /K 2 >>",
            "<< /S /P /P 8 0 R /Pg 6 0 R /K 3 >>",
        ),
    )

    assert references == [
        text_key("1. A. First title."),
        text_key("2. B. Second title."),
    ]


def test_line_repeated_in_a_tagged_running_header_stays_in_its_reference(
    tmp_path: Path,
):
    header = (54, 810, "Journal of Science 2024")
    references = _references(
        tmp_path,
        _tagged_page(
            header,
            (54, 700, "References"),
            (54, 680, "1. A. First title."),
            (54, 660, "2. B. Second title."),
        ),
        _tagged_page(
            header,
            (54, 700, "2024."),
            (54, 660, "Springer Nature remains neutral."),
        ),
        structure=(
            "<< /Type /StructTreeRoot /K [9 0 R 10 0 R 11 0 R] >>",
            "<< /S /H2 /P 8 0 R /Pg 4 0 R /K 1 >>",
            "<< /S /H2 /P 8 0 R /Pg 6 0 R /K 0 >>",
            "<< /S /P /P 8 0 R /Pg 6 0 R /K 2 >>",
        ),
    )

    assert references == [
        text_key("1. A. First title."),
        text_key("2. B. Second title. 2024."),
    ]


def test_untagged_references_before_tagged_note_heading_over_two_lines(
    tmp_path: Path,
):
    references = _references(
        tmp_path,
        _tagged_page(
            (54, 700, "References"),
            (54, 680, "1. A. First title."),
            (54, 660, "2. B. Second title."),
            (54, 620, "Note from the publisher"),
            (54, 608, "of this journal"),
            (54, 590, "Springer Nature remains neutral."),
        ),
        structure=(
            "<< /Type /StructTreeRoot /K [7 0 R 8 0 R 9 0 R] >>",
            "<< /S /H2 /P 6 0 R /Pg 4 0 R /K 0 >>",
            "<< /S /H2 /P 6 0 R /Pg 4 0 R /K [3 4] >>",
            "<< /S /P /P 6 0 R /Pg 4 0 R /K 5 >>",
        ),
    )

    assert references == [
        text_key("1. A. First title."),
        text_key("2. B. Second title."),
    ]


_NOTE_TEXT = "Springer Nature remains neutral with regard to claims."


@pytest.mark.parametrize("tagged", [True, False])
@pytest.mark.parametrize(
    "note",
    [("Publisher's note", _NOTE_TEXT), (f"Publisher's Note {_NOTE_TEXT}", "in maps.")],
    ids=["own line", "same line"],
)
def test_publisher_note_ends_the_references(
    tmp_path: Path, note: tuple[str, str], *, tagged: bool
):
    structure = (
        "<< /Type /StructTreeRoot /K [7 0 R 8 0 R 9 0 R 10 0 R 11 0 R] >>",
        "<< /S /H2 /P 6 0 R /Pg 4 0 R /K 0 >>",
        "<< /S /P /P 6 0 R /Pg 4 0 R /K 1 >>",
        "<< /S /P /P 6 0 R /Pg 4 0 R /K [2 3] >>",
        "<< /S /P /P 6 0 R /Pg 4 0 R /K 4 >>",
        "<< /S /P /P 6 0 R /Pg 4 0 R /K 5 >>",
    )
    references = _references(
        tmp_path,
        _tagged_page(
            (54, 700, "References"),
            (54, 680, "1. A. First title."),
            (54, 660, "2. B. Reading a"),
            (64, 640, "publisher's note. 2024."),
            (54, 600, note[0]),
            (54, 580, note[1]),
        ),
        structure=structure if tagged else (),
    )

    assert references == [
        text_key("1. A. First title."),
        text_key("2. B. Reading a publisher's note. 2024."),
    ]


@pytest.mark.parametrize("heading", ["Author contributions", "License and Terms"])
def test_references_end_before_new_section(tmp_path: Path, heading: str):
    references = _references(
        tmp_path,
        _tagged_page(
            (54, 700, "References"),
            (54, 680, "1. Author contributions to science."),
            (54, 660, "Journal 1:2."),
            (54, 620, heading),
            (54, 600, "Text after the last entry."),
        ),
    )

    assert references == [text_key("1. Author contributions to science. Journal 1:2.")]


def test_wrapped_author_contributions_in_a_reference(tmp_path: Path):
    references = _references(
        tmp_path,
        _tagged_page(
            (54, 700, "References"),
            (54, 680, "1. Lee A. Reporting"),
            (64, 660, "author contributions."),
            (64, 640, "J Ethics. 2019;4:1."),
            (54, 620, "2. B. Second title."),
        ),
    )

    assert references == [
        text_key("1. Lee A. Reporting author contributions. J Ethics. 2019;4:1."),
        text_key("2. B. Second title."),
    ]


@pytest.mark.parametrize(
    ("heading", "banner", "tagged"),
    [
        ("STAR+METHODS", "OPEN ACCESS Article", False),
        ("STAR METHODS:", "OPEN ACCESS Resource", False),
        ("STAR+METHODS", "OPEN ACCESS Article", True),
    ],
)
def test_methods_page_header_is_not_part_of_last_reference(
    tmp_path: Path, heading: str, banner: str, tagged: bool
):
    structure = (
        "<< /Type /StructTreeRoot /K [9 0 R 10 0 R 11 0 R 12 0 R 13 0 R] >>",
        "<< /S /H2 /P 8 0 R /Pg 4 0 R /K 0 >>",
        "<< /S /P /P 8 0 R /Pg 4 0 R /K 1 >>",
        "<< /S /P /P 8 0 R /Pg 6 0 R /K 0 >>",
        "<< /S /P /P 8 0 R /Pg 6 0 R /K 1 >>",
        "<< /S /H2 /P 8 0 R /Pg 6 0 R /K 2 >>",
    )
    references = _references(
        tmp_path,
        _tagged_page((54, 700, "References"), (54, 680, "1. A. First title.")),
        _tagged_page(
            (94, 790, "ll"),
            (77, 770, banner),
            (54, 740, heading),
            (54, 720, "KEY RESOURCES TABLE"),
        ),
        structure=structure if tagged else (),
    )

    assert references == [text_key("1. A. First title.")]


def test_export_keeps_tagged_title_and_abstract_after_references(tmp_path: Path):
    pdf = tmp_path / "paper.pdf"
    _pages_pdf(
        pdf,
        _tagged_page((54, 700, "References"), (54, 680, "1. A. First title.")),
        _tagged_page(
            (54, 700, "Article title in English"),
            (54, 680, "Abstract. Background and results."),
        ),
        structure=(
            "<< /Type /StructTreeRoot /K [9 0 R 10 0 R 11 0 R 12 0 R] >>",
            "<< /S /H2 /P 8 0 R /Pg 4 0 R /K 0 >>",
            "<< /S /P /P 8 0 R /Pg 4 0 R /K 1 >>",
            "<< /S /P /P 8 0 R /Pg 6 0 R /K 0 >>",
            "<< /S /P /P 8 0 R /Pg 6 0 R /K 1 >>",
        ),
    )

    source = tmp_path / "paper_en.txt"
    korean = tmp_path / "paper_ko.txt"
    for path in (source, korean):
        path.write_text(
            "p.1\nReferences\n1. A. First title.\np.2\nArticle title in English\n"
            "Abstract. Background and results.\n",
            encoding="utf-8",
        )
    assert main(["hwpx", str(pdf), str(source), str(korean)]) == 0
    _, section = _parts(korean.with_suffix(".hwpx"))
    text = _text(section)
    assert "1. A. First title." in text
    assert "Article title in English" in text
    assert "Abstract. Background and results." in text


def test_publisher_note_below_the_second_column(tmp_path: Path):
    entries = [f"{n}. A. Author, A Title (200{n}): {n}." for n in range(1, 8)]
    places = [(54, y) for y in (600, 580, 560, 540)] + [
        (320, y) for y in (660, 640, 620)
    ]
    references = _references(
        tmp_path,
        _tagged_page(
            (54, 680, "References"),
            *((x, y, text) for (x, y), text in zip(places, entries, strict=True)),
            (320, 580, "Publisher note"),
        ),
        structure=(
            "<< /Type /StructTreeRoot /K [7 0 R 8 0 R] >>",
            "<< /S /H2 /P 6 0 R /Pg 4 0 R /K 0 >>",
            "<< /S /P /P 6 0 R /Pg 4 0 R /K 8 >>",
        ),
    )

    assert references == [text_key(entry) for entry in entries]


def test_tagged_references_with_numbers_outside_the_tags(tmp_path: Path):
    references = _references(
        tmp_path,
        _tagged_page(
            (54, 700, "References"),
            (54, 680, "1. A. First title."),
            (54, 660, "2."),
            (66, 660, "B. Second title."),
            (54, 640, "3."),
            (66, 640, "C. Third title."),
        ),
        structure=(
            "<< /Type /StructTreeRoot /K [7 0 R 8 0 R 9 0 R] >>",
            "<< /S /H2 /P 6 0 R /Pg 4 0 R /K 0 >>",
            "<< /S /P /P 6 0 R /Pg 4 0 R /K 3 >>",
            "<< /S /P /P 6 0 R /Pg 4 0 R /K 5 >>",
        ),
    )

    assert references == [text_key("B. Second title."), text_key("C. Third title.")]


def test_finds_a_references_heading_level_with_the_other_column(tmp_path: Path):
    entries = [f"{n}. A. Author, A Title (200{n}): {n}." for n in range(1, 7)]
    places = [(54, 380), (54, 360), (320, 420), (320, 400), (320, 380), (320, 360)]

    references = _references(
        tmp_path,
        _tagged_page(
            (54, 420, "Text of the article."),
            (54, 400, "References"),
            *((x, y, text) for (x, y), text in zip(places, entries, strict=True)),
        ),
    )

    assert references == [text_key(entry) for entry in entries]


@pytest.mark.parametrize("tagged", [True, False])
def test_text_above_a_heading_across_both_columns_is_not_a_reference(
    tmp_path: Path, *, tagged: bool
):
    # Only the entries are tagged, or nothing is.
    structure = (
        "<< /Type /StructTreeRoot /K [7 0 R 8 0 R 9 0 R 10 0 R] >>",
        "<< /S /P /P 6 0 R /Pg 4 0 R /K 3 >>",
        "<< /S /P /P 6 0 R /Pg 4 0 R /K 5 >>",
        "<< /S /P /P 6 0 R /Pg 4 0 R /K 6 >>",
        "<< /S /P /P 6 0 R /Pg 4 0 R /K 7 >>",
    )

    references = _references(
        tmp_path,
        _tagged_page(
            (54, 500, "Left text of the article."),
            (320, 540, "Right text of the article."),
            (320, 520, "More right text."),
            (320, 500, "Last right text."),
            (54, 440, "References"),
            (54, 420, "1. A. First (2001): 1."),
            (320, 420, "2. B. Second (2002): 2."),
            (320, 400, "3. C. Third (2003): 3."),
        ),
        structure=structure if tagged else (),
    )

    assert references == [
        text_key("1. A. First (2001): 1."),
        text_key("2. B. Second (2002): 2."),
        text_key("3. C. Third (2003): 3."),
    ]


def test_reads_references_across_the_page_below_two_columns(tmp_path: Path):
    entry = "1. First, A. A long title that runs across the middle of the whole page."

    references = _references(
        tmp_path,
        _tagged_page(
            *((x, y, "Text of the article.") for x in (54, 320) for y in (500, 480)),
            (320, 460, "Last right text."),
            (54, 300, "References"),
            (54, 280, entry),
        ),
    )

    assert references == [text_key(entry)]


def test_reads_references_on_a_page_with_three_columns(tmp_path: Path):
    body = "Text of the article body."

    references = _references(
        tmp_path,
        _tagged_page(
            *((50, y, body) for y in (500, 480, 460, 440)),
            *((225, y, body) for y in (500, 480)),
            (225, 460, "References"),
            (225, 440, "1. A. First (2001): 1."),
            (225, 420, "2. B. Second (2002): 2."),
            (400, 500, "3. C. Third (2003): 3."),
            (400, 480, "4. D. Fourth (2004): 4."),
            (400, 460, "5. E. Fifth (2005): 5."),
        ),
    )

    assert references == [
        text_key("1. A. First (2001): 1."),
        text_key("2. B. Second (2002): 2."),
        text_key("3. C. Third (2003): 3."),
        text_key("4. D. Fourth (2004): 4."),
        text_key("5. E. Fifth (2005): 5."),
    ]


def test_numbered_references_start_only_at_the_next_number(tmp_path: Path):
    references = _references(
        tmp_path,
        _tagged_page(
            (54, 700, "References"),
            (54, 680, "1. First, A. A title in a journal."),
            (54, 660, "Hepatol. 18, 493 (2021)."),
            (54, 640, "2. Second, B. A title and its pages,"),
            (54, 620, "385. Journal (2022)."),
        ),
    )

    assert references == [
        text_key("1. First, A. A title in a journal. Hepatol. 18, 493 (2021)."),
        text_key("2. Second, B. A title and its pages, 385. Journal (2022)."),
    ]


def test_pages_that_run_into_the_next_line_do_not_start_a_reference(tmp_path: Path):
    lines = [
        "1. First, A. One title. J One. 2001;1:10-",
        "4. doi: 10.1000/one",
        "2. Second, B. Two title. J Two. 2002;2:20-9.",
        "3. Third, C. Three title. J Three. 2003;3:30-9.",
    ]

    references = _references(
        tmp_path,
        _tagged_page(
            (54, 420, "References"),
            *((54, 400 - 20 * i, line) for i, line in enumerate(lines)),
        ),
    )

    assert references == [
        text_key(" ".join(lines[:2])),
        text_key(lines[2]),
        text_key(lines[3]),
    ]


def test_splits_columns_that_meet_right_of_the_middle(tmp_path: Path):
    # The left column ends right of the middle of the page, which is at 297.5.
    left = "with a title that is as wide as the left column of this"
    right = "goes on in the right column"

    references = _references(
        tmp_path,
        _tagged_page(
            (70, 420, "References"),
            (70, 400, "1. First, A. (2001). One"),
            *((82, y, left) for y in (380, 360, 340, 320, 300)),
            (330, 400, "2. Second, B. (2002). Two"),
            *((342, y, right) for y in (380, 360)),
            (330, 340, "3. Third, C. (2003). Three"),
            *((342, y, right) for y in (320, 300)),
        ),
    )

    assert references == [
        text_key(" ".join(["1. First, A. (2001). One", *[left] * 5])),
        text_key(f"2. Second, B. (2002). Two {right} {right}"),
        text_key(f"3. Third, C. (2003). Three {right} {right}"),
    ]


def test_number_at_the_middle_of_the_page_starts_the_second_column(tmp_path: Path):
    right = "goes on in the right column"

    references = _references(
        tmp_path,
        _tagged_page(
            (54, 420, "References"),
            (54, 400, "1. First, A. (2001). One"),
            *((66, y, "goes on in the left column") for y in (380, 360, 340)),
            (297, 400, "2. Second, B. (2002). Two"),
            *((312, y, right) for y in (380, 360, 340)),
        ),
    )

    assert references == [
        text_key("1. First, A. (2001). One" + " goes on in the left column" * 3),
        text_key(f"2. Second, B. (2002). Two {right} {right} {right}"),
    ]


def test_splits_references_whose_year_has_no_full_stop(tmp_path: Path):
    references = _references(
        tmp_path,
        _tagged_page(
            (54, 700, "References"),
            (54, 680, "Abduo J, Lyons K (2012) First title."),
            (54, 660, "J Dent 1:2."),
            (54, 640, "Ahlers M (2009) Second title."),
        ),
    )

    assert references == [
        text_key("Abduo J, Lyons K (2012) First title. J Dent 1:2."),
        text_key("Ahlers M (2009) Second title."),
    ]


def test_reads_words_and_a_spaced_heading_without_space_characters(tmp_path: Path):
    pdf = tmp_path / "paper.pdf"
    heading = "[" + " -200 ".join(f"({letter})" for letter in "REFERENCES") + "] TJ"
    _one_page_pdf(
        pdf,
        f"BT /F1 10 Tf 54 700 Td {heading} ET\n"
        "BT /F1 10 Tf 54 680 Td [(1.) -200 (First,) -200 (A.) -200 (Title.)] TJ ET\n",
    )

    assert read_paper_pdf(pdf).references == ["1. First, A. Title."]


def test_keeps_tagged_text_after_a_span_inside_it(tmp_path: Path):
    # InDesign writes the tab after the number as a span without an ID.
    references = _references(
        tmp_path,
        "/H1 << /MCID 0 >> BDC BT /F1 10 Tf 54 700 Td (References) Tj ET EMC\n"
        "/P << /MCID 1 >> BDC BT /F1 10 Tf 54 680 Td (1.) Tj "
        "/Span << /ActualText (\\t) >> BDC ( ) Tj EMC "
        "16 0 Td (A. First,) Tj 0 -20 Td (A title.) Tj ET EMC\n"
        "/Artifact BMC BT /F1 10 Tf 54 640 Td (Footer) Tj ET EMC\n"
        "BT /F1 10 Tf 54 620 Td (Text without a tag) Tj ET\n",
        structure=(
            "<< /Type /StructTreeRoot /K [7 0 R 8 0 R] >>",
            "<< /S /H1 /P 6 0 R /Pg 4 0 R /K 0 >>",
            "<< /S /P /P 6 0 R /Pg 4 0 R /K 1 >>",
        ),
    )

    assert references == [text_key("1. A. First, A title.")]


def test_text_after_a_span_that_starts_a_tag_is_in_that_tag(tmp_path: Path):
    tab = "/Span << /ActualText (\\t) >> BDC ( ) Tj EMC "

    references = _references(
        tmp_path,
        "/H1 << /MCID 0 >> BDC BT /F1 10 Tf 54 700 Td (References) Tj ET EMC\n"
        "/P << /MCID 1 >> BDC BT /F1 10 Tf 54 680 Td (1. A. First, A title.) Tj "
        "ET EMC\n"
        f"/P << /MCID 2 >> BDC BT /F1 10 Tf 54 660 Td {tab}(2.) Tj {tab}"
        "16 0 Td (B. Second,) Tj ET EMC\n"
        "/P << /MCID 3 >> BDC BT /F1 10 Tf 70 640 Td (Another title.) Tj ET EMC\n",
        structure=(
            "<< /Type /StructTreeRoot /K [7 0 R 8 0 R 9 0 R] >>",
            "<< /S /H1 /P 6 0 R /Pg 4 0 R /K 0 >>",
            "<< /S /P /P 6 0 R /Pg 4 0 R /K 1 >>",
            "<< /S /P /P 6 0 R /Pg 4 0 R /K [2 3] >>",
        ),
    )

    assert references == [
        text_key("1. A. First, A title."),
        text_key("2. B. Second, Another title."),
    ]


def test_running_text_with_a_page_number_is_not_a_reference(tmp_path: Path):
    entry = "First, A. A title in a journal, 2001."
    # The bottom line of the last page looks like a footer, but it stands once.
    references = _references(
        tmp_path,
        _tagged_page((54, 700, "Text."), (54, 40, "Frontiers in Testing 11 site.org")),
        _tagged_page(
            (54, 700, "References"),
            (54, 680, entry),
            (54, 40, "Frontiers in Testing 12 site.org"),
        ),
        _tagged_page((54, 700, "Journal 13, 45."), (54, 40, "Another journal 13.")),
    )

    assert references == [text_key(entry + "Journal 13, 45. Another journal 13.")]


@pytest.mark.parametrize(
    ("number", "title_en", "title_ko"),
    [
        ("1.1", ". 2 groups", ". 2개 집단"),
        ("1-2", ". 2 groups", ". 2개 집단"),
        ("1\u20132", ". 2 groups", ". 2개 집단"),
        ("2.3.4", ". 2 groups", ". 2개 집단"),
        ("3.1", " Descriptive statistics", " 기술 통계"),
    ],
)
def test_compound_table_reference_in_prose(
    tmp_path: Path, number: str, title_en: str, title_ko: str
) -> None:
    pdf = tmp_path / "paper.pdf"
    source = tmp_path / "paper_en.txt"
    korean = tmp_path / "paper_ko.txt"
    reference = f"Table {number} shows the results."
    caption = f"Table {number}{title_en}"
    _one_page_pdf(
        pdf,
        _caption(50, 100, "Learning Again")
        + _caption(50, 140, reference)
        + _caption(50, 190, caption)
        + _boxed_grid(50, 200, 550, 320, "Group Score A 10"),
    )
    source.write_text(
        f"p.1\nLearning Again\n{reference}\n{caption}\n", encoding="utf-8"
    )
    prose = f"표 {number}에서 결과를 볼 수 있다."
    title = f"표 {number}{title_ko}"
    korean.write_text(f"p.1\n다시 배우기\n{prose}\n{title}\n", encoding="utf-8")

    assert main(["hwpx", str(pdf), str(source), str(korean)]) == 0

    _, section = _parts(korean.with_suffix(".hwpx"))
    texts = [_text(p) for p in section.findall("{*}p")]
    assert texts[-3:] == [
        prose,
        f"표 {number}. {title_ko.lstrip('. ')}",
        "GroupScoreA10",
    ]


@pytest.mark.parametrize(
    ("number", "translated"),
    [("3\u20131", "3-1"), ("3-1", "3\u20131"), ("3\u20131", "3-2")],
)
def test_manual_table_dashes(
    inputs: tuple[Path, Path, Path], number: str, translated: str
) -> None:
    pdf, source, korean = inputs
    _one_page_pdf(pdf, _caption(50, 100, "Learning Again"))
    source.write_text(
        f"Learning Again\nTable {number} Descriptive statistics\n", encoding="utf-8"
    )
    korean.write_text(f"다시 배우기\n표 {translated} 기술 통계\n", encoding="utf-8")
    tables = pdf.with_name("tables.json")
    tables.write_text(json.dumps({number: {"rows": [["A", "B"]]}}), encoding="utf-8")

    result = main(["hwpx", str(pdf), str(source), str(korean), "--tables", str(tables)])
    if translated == "3-2":
        assert result == 1
        return
    assert result == 0
    _, section = _parts(korean.with_suffix(".hwpx"))
    assert [_text(p) for p in section.findall("{*}p")][-2:] == [
        f"표 {number}. 기술 통계",
        "AB",
    ]


@pytest.mark.parametrize(
    ("translated", "year"),
    [("\u20132019년", "2019년"), ("-2019", "2019"), ("-2019년", "2019년")],
)
def test_table_year_title(
    inputs: tuple[Path, Path, Path], translated: str, year: str
) -> None:
    pdf, source, korean = inputs
    caption = "Table 1\u20132019 survey results"
    _one_page_pdf(
        pdf,
        _caption(50, 100, "Learning Again")
        + _caption(50, 190, caption)
        + _boxed_grid(50, 200, 550, 320, "Group Score A 10"),
    )
    source.write_text(f"Learning Again\n{caption}\n", encoding="utf-8")
    korean.write_text(f"다시 배우기\n표 1{translated} 조사 결과\n", encoding="utf-8")

    assert main(["hwpx", str(pdf), str(source), str(korean)]) == 0
    _, section = _parts(korean.with_suffix(".hwpx"))
    assert [_text(p) for p in section.findall("{*}p")][-2:] == [
        f"표 1. {year} 조사 결과",
        "GroupScoreA10",
    ]


@pytest.mark.parametrize("grid", [True, False])
def test_wrapped_compound_caption(tmp_path: Path, grid: bool) -> None:
    pdf = tmp_path / "paper.pdf"
    source = tmp_path / "paper_en.txt"
    korean = tmp_path / "paper_ko.txt"
    _one_page_pdf(
        pdf,
        _caption(50, 100, "Learning Again")
        + _caption(50, 140, "Table 3.1 shows the results.")
        + _caption(50, 175, "Table 3.1 Descriptive statistics of the")
        + _caption(50, 190, "study sample")
        + (_boxed_grid(50, 200, 550, 320, "Group Score A 10") if grid else ""),
    )
    source.write_text(
        "p.1\nLearning Again\nTable 3.1 shows the results.\n"
        "Table 3.1 Descriptive statistics of the study sample\n"
        "p.2\nTable 3.1 Descriptive statistics of the study sample (continued)\nEnd.\n",
        encoding="utf-8",
    )
    korean.write_text(
        "p.1\n다시 배우기\n표 3.1에서 결과를 볼 수 있다.\n표 3.1 표본의 기술 통계\n"
        "p.2\n표 3.1 표본의 기술 통계 (계속)\n끝.\n",
        encoding="utf-8",
    )
    command = ["hwpx", str(pdf), str(source), str(korean)]
    if not grid:
        assert main(command) == 1
        tables = tmp_path / "tables.json"
        tables.write_text(
            '{"3.1":{"rows":[["집단","점수"],["A","10"]]}}', encoding="utf-8"
        )
        command.extend(["--tables", str(tables)])

    assert main(command) == 0

    _, section = _parts(korean.with_suffix(".hwpx"))
    texts = [_text(p) for p in section.findall("{*}p")]
    assert texts[-5:] == [
        "표 3.1에서 결과를 볼 수 있다.",
        "표 3.1. 표본의 기술 통계",
        "GroupScoreA10" if grid else "집단점수A10",
        "[p.2]",
        "끝.",
    ]


@pytest.mark.parametrize("manual", [False, True])
@pytest.mark.parametrize(
    ("label", "translated"),
    [
        ("Figure 2", "그림 2"),
        ("Figure 2a", "그림 2a"),
        ("Figure 2A", "그림 2A"),
        ("Fig. 2b", "그림 2b"),
        ("Figure 3.1a", "그림 3.1a"),
        ("Figures 2a and 2b", "그림 2a와 2b"),
        ("Table 3.2a", "표 3.2a"),
        ("Figures 2 and 3", "그림 2와 3"),
        ("Figs. 2 and 3", "그림 2와 3"),
        ("Table 3.2", "표 3.2"),
        ("Tables 3.2 and 3.3", "표 3.2와 3.3"),
    ],
)
def test_joint_reference(
    tmp_path: Path, label: str, translated: str, *, manual: bool
) -> None:
    pdf = tmp_path / "paper.pdf"
    source = tmp_path / "paper_en.txt"
    korean = tmp_path / "paper_ko.txt"
    _one_page_pdf(pdf, _caption(50, 100, "Learning Again"))
    reference = f"표 3.1 및 {translated}는 결과를 보여 준다."
    source.write_text(
        f"Learning Again\nTable 3.1 and {label} show the results.\nMore prose."
        + ("\nTable 3.1. Descriptive statistics" if manual else ""),
        encoding="utf-8",
    )
    korean.write_text(
        f"다시 배우기\n{reference}\n이어지는 본문."
        + ("\n표 3.1. 기술 통계" if manual else ""),
        encoding="utf-8",
    )
    command = ["hwpx", str(pdf), str(source), str(korean)]
    expected = [reference, "이어지는 본문."]
    if manual:
        tables = tmp_path / "tables.json"
        tables.write_text('{"3.1":{"rows":[["집단","점수"]]}}', encoding="utf-8")
        command.extend(["--tables", str(tables)])
        expected.extend(["표 3.1. 기술 통계", "집단점수"])

    assert main(command) == 0
    _, section = _parts(korean.with_suffix(".hwpx"))
    texts = [_text(p) for p in section.findall("{*}p")]
    assert texts[-len(expected) :] == expected


def test_prose_alone_cannot_confirm_a_manual_table(tmp_path: Path) -> None:
    pdf = tmp_path / "paper.pdf"
    source = tmp_path / "paper_en.txt"
    korean = tmp_path / "paper_ko.txt"
    tables = tmp_path / "tables.json"
    _one_page_pdf(pdf, _caption(50, 100, "Learning Again"))
    source.write_text("Learning Again\nTable 3.1 shows results.", encoding="utf-8")
    korean.write_text("다시 배우기\n표 3.1에서 결과를 볼 수 있다.", encoding="utf-8")
    tables.write_text('{"3.1":{"rows":[["A"]]}}', encoding="utf-8")
    command = ["hwpx", str(pdf), str(source), str(korean)]

    assert main([*command, "--tables", str(tables)]) == 1
    assert main(command) == 0


def _plain_caption_inputs(
    tmp_path: Path, stream: str, source: str, korean: str
) -> tuple[list[str], Path]:
    """Return an export command for a PDF with no grid, and its output path."""
    pdf = tmp_path / "paper.pdf"
    source_path = tmp_path / "paper_en.txt"
    korean_path = tmp_path / "paper_ko.txt"
    tables = tmp_path / "tables.json"
    _one_page_pdf(pdf, _caption(50, 100, "Learning Again") + stream)
    source_path.write_text(source, encoding="utf-8")
    korean_path.write_text(korean, encoding="utf-8")
    tables.write_text('{"1":{"rows":[["집단","점수"]]}}', encoding="utf-8")
    command = ["hwpx", str(pdf), str(source_path), str(korean_path)]
    return [*command, "--tables", str(tables)], korean_path.with_suffix(".hwpx")


@pytest.mark.parametrize("translated", ["표 1 집단별 점수", "표 1. 집단별 점수"])
@pytest.mark.parametrize("place", ["body", "bold", "after references"])
def test_plain_number_caption(tmp_path: Path, place: str, translated: str) -> None:
    caption = "Table 1 Scores by group"
    stream = _caption(50, 190, caption)
    source, korean = f"{caption}\nEnd.", f"{translated}\n끝."
    if place == "after references":
        entry = "Smith, J. (2020). Learning. Journal, 1(2), 3."
        stream = (
            _caption(50, 130, "References") + _caption(50, 150, _escape(entry)) + stream
        )
        source = f"References\n{entry}\n{source}"
        korean = f"참고문헌\n{entry}\n{korean}"
    command, output = _plain_caption_inputs(
        tmp_path,
        stream,
        f"Learning Again\nTable 1 shows the scores.\n{source}\n",
        f"다시 배우기\n표 1은 점수를 보여 준다.\n{korean}\n",
    )
    if place == "bold":
        pdf = tmp_path / "paper.pdf"
        title = _caption(50, 100, "Learning Again")
        _pages_pdf(pdf, title + stream, font="Helvetica-Bold")
        assert text_key(caption) in read_paper_pdf(pdf).headings

    assert main(command) == 0
    _, section = _parts(output)
    texts = [_text(p) for p in section.findall("{*}p")]
    assert "표 1은 점수를 보여 준다." in texts
    assert texts[-3:] == ["표 1. 집단별 점수", "집단점수", "끝."]
    if place == "after references":
        assert texts[texts.index("참고문헌") + 1 : -3] == [entry]


@pytest.mark.parametrize("url", ["", " https://doi.org/10.1234/example"])
def test_plain_caption_inside_the_reference_list(tmp_path: Path, url: str) -> None:
    first = f"Adams, K. (2019). Teaching. Journal, 2(1), 4.{url}"
    second = "Smith, J. (2020). Learning. Journal, 1(2), 3."
    lines = ["References", first, "Table 1 Scores", "by group", "Group A", second]
    stream = "".join(
        _caption(50, 130 + 20 * index, _escape(line))
        for index, line in enumerate(lines)
    )
    # The translation input normally leaves the reference list out.
    command, output = _plain_caption_inputs(
        tmp_path,
        stream,
        "Learning Again\nTable 1 Scores by group\nEnd.\n",
        "다시 배우기\n표 1 집단별 점수\n끝.\n",
    )

    assert main(command) == 0
    _, section = _parts(output)
    texts = [_text(p) for p in section.findall("{*}p")]
    start = texts.index("참고문헌") + 1
    # The reader also takes a DOI on the first page for the paper's own URL.
    source_url = [f"출처 URL {url}"] if url else []
    assert texts[start:] == [first, second, *source_url]


@pytest.mark.parametrize(
    "title",
    [
        "Table 1: Scores by group in the survey.",
        '"Table 1: Scores by group in the survey."',
        "Table 1 - Scores by group in the survey.",
    ],
)
def test_reference_title_that_repeats_a_plain_caption(
    tmp_path: Path, title: str
) -> None:
    first = f"Adams, K. (2019). {title} Press."
    second = "Smith, J. (2020). Learning. Journal, 1(2), 3."
    # The caption itself is read into the entry whose title repeats it.
    lines = ["References", first, "Table 1 Scores by group", "Group A", second]
    stream = "".join(
        _caption(50, 130 + 20 * index, _escape(line))
        for index, line in enumerate(lines)
    )
    command, output = _plain_caption_inputs(
        tmp_path,
        stream,
        "Learning Again\nTable 1 Scores by group\nEnd.\n",
        "다시 배우기\n표 1 집단별 점수\n끝.\n",
    )

    assert main(command) == 0
    _, section = _parts(output)
    texts = [_text(p) for p in section.findall("{*}p")]
    assert texts[texts.index("참고문헌") + 1 :] == [first, second]


@pytest.mark.parametrize(
    ("source", "translated"),
    [
        ("Table 1 shows the scores.", "표 1은 점수를 보여 준다."),
        ("Table 1 shows the scores.", "표 1 전체에서 점수를 볼 수 있다."),
        ("Table 1 shows the scores.[12]", "표 1 전체에서 점수를 볼 수 있다.[12]"),
        ("Table 1 shows the scores [1, 2].", "표 1 전체에서 점수를 볼 수 있다 [1, 2]."),
        ("Table 1 shows the scores.3,4", "표 1 전체에서 점수를 볼 수 있다.3,4"),
        ("Table 1 shows the scores.3, 4", "표 1 전체에서 점수를 볼 수 있다.3, 4"),
        ("Table 1 shows the scores.\u00b9", "표 1 전체에서 점수를 볼 수 있다.\u00b9"),
        (
            "Table 1 shows the scores (Smith, 2020).",
            "표 1 전체에서 점수를 볼 수 있다(Smith, 2020).",
        ),
        ("Table 1 and Figure 2 show the scores.", "표 1 및 그림 2 참조"),
        ("Table 1 Scores by group", "표 2 집단별 점수"),
    ],
)
def test_plain_number_prose_is_not_a_caption(
    tmp_path: Path, source: str, translated: str
) -> None:
    paper = PaperPDF(Bibliography(""))

    assert aligned_table_caption(source, translated, paper) is None
    command, _ = _plain_caption_inputs(
        tmp_path, "", f"Learning Again\n{source}\n", f"다시 배우기\n{translated}\n"
    )
    assert main(command) == 1


@pytest.mark.parametrize(
    ("source", "translated"),
    [
        ("Table 1 Title", "표 1 제목"),
        ("Table 1 Scores by group [12]", "표 1 집단별 점수 [12]"),
        ("Table 1 Schools in Canada (2020)", "표 1 학교 현황, 캐나다 (2020)"),
        ("Table 1 Schools in Canada (2020).", "표 1 학교 현황, 캐나다 (2020)."),
        ("Table 1 Schools, Canada (2019-2020).", "표 1 학교, 캐나다(2019-2020년)."),
    ],
)
def test_plain_number_caption_that_ends_like_a_citation(
    tmp_path: Path, source: str, translated: str
) -> None:
    assert aligned_table_caption(source, translated, PaperPDF(Bibliography("")))
    command, _ = _plain_caption_inputs(
        tmp_path, "", f"Learning Again\n{source}\n", f"다시 배우기\n{translated}\n"
    )
    assert main(command) == 0


def test_plain_number_prose_that_starts_like_the_grid_title_stays_prose() -> None:
    grid = PaperTable("1", "Results", [["A"]], "")
    paper = PaperPDF(Bibliography(""), tables={"1": grid})
    source = "Table 1 results indicate a gain."

    assert (
        aligned_table_caption(source, "표 1의 결과는 향상을 보여 준다.", paper) is None
    )
    assert aligned_table_caption("Table 1 Results", "표 1 결과", paper)


def test_caption_in_the_other_column_does_not_claim_a_grid(tmp_path: Path):
    pdf = tmp_path / "paper.pdf"
    # A caption in the right column above a boxed key-points grid in the left one.
    _one_page_pdf(
        pdf,
        "BT /F1 12 Tf 320 520 Td (Table 1. Results) Tj ET\n"
        "54 450 220 54 re S\n164 450 m 164 504 l S\n54 477 m 274 477 l S\n"
        "BT /F1 10 Tf 64 487 Td (Key) Tj ET\nBT /F1 10 Tf 174 487 Td (Point) Tj ET\n"
        "BT /F1 10 Tf 64 460 Td (One) Tj ET\nBT /F1 10 Tf 174 460 Td (Two) Tj ET\n",
    )

    paper = read_paper_pdf(pdf)

    assert paper.tables == {}
    assert paper.table_boxes == {}


def _boxed_grid(x0: int, top: int, x1: int, bottom: int, cells: str) -> str:
    """Draw a grid with two words of ``cells`` a row, coordinates from the top.

    The word ``-`` in the first column joins the cell with the one above.
    """
    words = cells.split()
    rows = len(words) // 2
    low, high = 842 - bottom, 842 - top
    middle_x = (x0 + x1) // 2
    ys = [high - (high - low) * row // rows for row in range(1, rows + 1)]
    stream = (
        f"{x0} {low} {x1 - x0} {high - low} re S\n"
        f"{middle_x} {low} m {middle_x} {high} l S\n"
    )
    for row, y in enumerate(ys[:-1]):
        left = middle_x if words[2 * row + 2] == "-" else x0
        stream += f"{left} {y} m {x1} {y} l S\n"
    spots = [(x, y) for y in ys for x in (x0, middle_x)]
    for (x, y), word in zip(spots, words, strict=True):
        if word != "-":
            stream += f"BT /F1 10 Tf {x + 10} {y + 10} Td ({word}) Tj ET\n"
    return stream


def test_reads_both_tables_side_by_side_in_two_columns(tmp_path: Path):
    pdf = tmp_path / "paper.pdf"
    _one_page_pdf(
        pdf,
        "BT /F1 12 Tf 50 652 Td (Table 1. Left) Tj ET\n"
        + _boxed_grid(50, 200, 290, 500, "a b c d")
        + "BT /F1 12 Tf 310 552 Td (Table 2. Right) Tj ET\n"
        + _boxed_grid(310, 300, 550, 450, "e f g h"),
    )

    paper = read_paper_pdf(pdf)

    assert {number: table.rows for number, table in paper.tables.items()} == {
        "1": [["a", "b"], ["c", "d"]],
        "2": [["e", "f"], ["g", "h"]],
    }
    assert paper.tables["2"].caption == "Right"


def test_caption_over_two_side_by_side_grids_claims_only_the_first(tmp_path: Path):
    pdf = tmp_path / "paper.pdf"
    _one_page_pdf(
        pdf,
        "BT /F1 12 Tf 50 652 Td "
        "(Table 1. One caption that runs across both columns of the whole page) Tj ET\n"
        + _boxed_grid(50, 200, 290, 400, "a b c d")
        + _boxed_grid(310, 205, 550, 405, "e f g h"),
    )

    paper = read_paper_pdf(pdf)

    assert paper.tables["1"].rows == [["a", "b"], ["c", "d"]]
    assert len(paper.table_boxes[1]) == 1


def _caption(x: int, top: int, text: str) -> str:
    return f"BT /F1 12 Tf {x} {842 - top} Td ({text}) Tj ET\n"


def _column_text(x: int, tops: range) -> str:
    return "".join(_caption(x, top, "Body text of the column") for top in tops)


@pytest.mark.parametrize(
    ("stream", "captions"),
    [
        pytest.param(
            _caption(50, 190, "Table 1. Left")
            + _boxed_grid(50, 200, 290, 400, "a b c d")
            + _caption(310, 190, "Table 2. Right")
            + _boxed_grid(310, 200, 550, 400, "e f g h"),
            {"1": "Left", "2": "Right"},
            id="two-captions",
        ),
        pytest.param(
            _caption(50, 190, "Table 1. Left")
            + _boxed_grid(50, 200, 290, 500, "a b c d")
            # The first cells of the left grid stand at 340.
            + _caption(310, 340, "Table 2. Right")
            + _boxed_grid(310, 350, 550, 500, "e f g h"),
            {"1": "Left", "2": "Right"},
            id="caption-level-with-a-cell",
        ),
        pytest.param(
            _caption(50, 190, "Table 1. Left")
            + _boxed_grid(50, 200, 290, 400, "a b c d")
            + _column_text(310, range(160, 420, 15)),
            {"1": "Left"},
            id="caption-level-with-body-text-on-the-right",
        ),
        pytest.param(
            _caption(50, 190, "Table 1")
            + _boxed_grid(50, 200, 290, 400, "a b c d")
            + _column_text(310, range(160, 420, 15)),
            {"1": ""},
            id="bare-number-level-with-body-text",
        ),
        pytest.param(
            _column_text(50, range(160, 420, 15))
            + _caption(310, 190, "Table 1. Right")
            + _boxed_grid(310, 200, 550, 400, "a b c d"),
            {"1": "Right"},
            id="caption-level-with-body-text-on-the-left",
        ),
        pytest.param(
            _caption(50, 190, "Table 1. One caption that runs across both columns")
            + _caption(330, 190, "of the whole page")
            + _boxed_grid(50, 200, 290, 400, "a b c d")
            + _boxed_grid(310, 205, 550, 405, "e f g h"),
            {"1": "One caption that runs across both columns of the whole page"},
            id="caption-across-both-columns",
        ),
        pytest.param(
            _caption(50, 190, "Table 1.")
            + _caption(120, 190, "Set after a tab")
            + _boxed_grid(120, 200, 500, 400, "a b c d")
            + "".join(
                _caption(50, top, "Body text that runs over the full width " * 2)
                for top in range(420, 600, 15)
            ),
            {"1": "Set after a tab"},
            id="wide-gap-in-one-column",
        ),
        pytest.param(
            _caption(50, 190, "Table")
            + _caption(110, 190, "1. Set apart")
            + _boxed_grid(50, 200, 500, 400, "a b c d"),
            {"1": "Set apart"},
            id="wide-gap-inside-the-label",
        ),
    ],
)
def test_reads_captions_that_share_a_line_with_the_other_column(
    tmp_path: Path, stream: str, captions: dict[str, str]
):
    pdf = tmp_path / "paper.pdf"
    _one_page_pdf(pdf, stream)

    tables = read_paper_pdf(pdf).tables

    assert {number: table.caption for number, table in tables.items()} == captions


_TWO_TABLES = (
    _caption(50, 190, "Table 1. Left")
    + _boxed_grid(50, 200, 290, 500, "a b c d")
    + _caption(310, 290, "Table 2. Right")
    + _boxed_grid(310, 300, 550, 500, "e f g h")
)


@pytest.mark.parametrize(
    ("stream", "notes"),
    [
        pytest.param(
            _TWO_TABLES + _caption(310, 515, "Note. Right only"),
            {"1": "", "2": "Right only"},
            id="right",
        ),
        pytest.param(
            _TWO_TABLES + _caption(50, 515, "Note. Left only"),
            {"1": "Left only", "2": ""},
            id="left",
        ),
        pytest.param(
            _TWO_TABLES
            + _caption(50, 515, "Note. Left one")
            + _caption(310, 515, "Note. Right one")
            + _caption(50, 529, "goes on")
            + _caption(310, 529, "goes on too"),
            {"1": "Left one goes on", "2": "Right one goes on too"},
            id="both-on-one-line",
        ),
        pytest.param(
            _TWO_TABLES
            + _caption(50, 515, "Note. One note that runs across both columns of the")
            + _caption(340, 515, "whole page"),
            dict.fromkeys(
                "12", "One note that runs across both columns of the whole page"
            ),
            id="across-both-columns",
        ),
        pytest.param(
            _caption(50, 190, "Table 1. Wide")
            + _boxed_grid(50, 200, 550, 400, "a b c d")
            + _caption(50, 415, "Note. Left one")
            + _caption(50, 429, "goes on")
            + _column_text(50, range(460, 700, 14))
            + _column_text(310, range(415, 700, 14)),
            {"1": "Left one goes on"},
            id="below-a-table-across-both-columns",
        ),
        pytest.param(
            _caption(200, 190, "Table 1. Narrow")
            + _boxed_grid(200, 200, 400, 400, "a b c d")
            + _caption(50, 415, "Note. At the margin"),
            {"1": "At the margin"},
            id="at-the-margin-of-a-page-with-one-column",
        ),
        pytest.param(
            "".join(
                _caption(50, top, f"Table {number}. Wide")
                + _boxed_grid(50, top + 10, 545, top + 110, "a b c d")
                + _caption(50, top + 125, "Note. * p < .05")
                + _caption(240, top + 125, "** p < .01")
                for number, top in ((1, 90), (2, 290), (3, 490))
            ),
            dict.fromkeys("123", "* p < .05 ** p < .01"),
            id="spaced-notes-on-a-page-with-one-column",
        ),
        pytest.param(
            _caption(50, 190, "Table 1. Left")
            + _boxed_grid(50, 200, 290, 500, "a b c d")
            + _caption(310, 290, "Table 2. Right")
            + _boxed_grid(325, 300, 550, 500, "e f g h")
            + _caption(310, 515, "Note. Right only"),
            {"1": "", "2": "Right only"},
            id="below-an-indented-table",
        ),
        pytest.param(
            _caption(50, 190, "Table 1. Left")
            + _boxed_grid(50, 200, 290, 500, "a b c d")
            + _caption(310, 290, "Table 2. Right")
            + _boxed_grid(340, 300, 550, 500, "e f g h")
            + _caption(310, 515, "Note. Right only"),
            {"1": "", "2": "Right only"},
            id="below-a-far-indented-table",
        ),
        pytest.param(
            _caption(50, 190, "Table 1. Left")
            + _boxed_grid(50, 200, 190, 500, "a b c d")
            + _caption(50, 515, "Note. * p < .05")
            + _caption(200, 515, "** p < .01")
            + _caption(310, 290, "Table 2. Right")
            + _boxed_grid(310, 300, 550, 500, "e f g h"),
            {"1": "* p < .05 ** p < .01", "2": ""},
            id="spaced-note-below-a-narrow-table",
        ),
        pytest.param(
            _caption(50, 190, "Table 1. Wide")
            + _boxed_grid(50, 200, 550, 400, "a b c d")
            + _caption(50, 415, "Note. Left one")
            + _caption(50, 429, "goes on")
            + _column_text(310, range(415, 457, 14)),
            {"1": "Left one goes on"},
            id="beside-three-lines-below-a-table-across-both-columns",
        ),
        pytest.param(
            _caption(50, 190, "Table 1. Wide")
            + _boxed_grid(50, 200, 550, 400, "a b c d")
            + _caption(50, 415, "Note. Left one")
            + _caption(50, 429, "goes on")
            + _column_text(310, range(415, 471, 28))
            + _caption(310, 429, "Results")
            + _caption(310, 457, "Discussion"),
            {"1": "Left one goes on"},
            id="beside-short-lines-below-a-table-across-both-columns",
        ),
        pytest.param(
            # No line starts at 240 alone, so these are parts of the note.
            _caption(50, 190, "Table 1. Narrow")
            + _boxed_grid(50, 200, 220, 400, "a b c d")
            + _caption(50, 415, "Note. * p < .05")
            + _caption(240, 415, "** p < .01, two-tailed test")
            + _caption(50, 429, "a First group")
            + _caption(240, 429, "b Second group of learners")
            + _caption(50, 443, "c Third")
            + _caption(240, 443, "d Fourth"),
            {
                "1": "* p < .05 ** p < .01, two-tailed test a First group "
                "b Second group of learners c Third d Fourth"
            },
            id="spaced-note-with-long-and-short-parts",
        ),
        pytest.param(
            # The text in the box at 240 stands alone, but is in a grid.
            _caption(50, 190, "Table 1. Narrow")
            + _boxed_grid(50, 200, 220, 400, "a b c d")
            + _caption(50, 415, "Note. * p < .05")
            + _caption(240, 415, "** p < .01, two-tailed test")
            + _caption(50, 429, "a First group")
            + _caption(240, 429, "b Second group of learners")
            + _caption(50, 443, "c Third")
            + _caption(240, 443, "d Fourth")
            + _caption(50, 590, "Table 2. Boxes")
            + "50 42 480 200 re S\n230 42 m 230 242 l S\n"
            + _caption(240, 700, "Alone in its cell"),
            {
                "1": "* p < .05 ** p < .01, two-tailed test a First group "
                "b Second group of learners c Third d Fourth",
                "2": "",
            },
            id="spaced-note-above-a-cell-at-the-same-place",
        ),
    ],
)
def test_reads_a_note_only_from_the_column_of_the_table(
    tmp_path: Path, stream: str, notes: dict[str, str]
):
    pdf = tmp_path / "paper.pdf"
    _one_page_pdf(pdf, stream)

    tables = read_paper_pdf(pdf).tables

    assert {number: table.note for number, table in tables.items()} == notes


_LEFT = _caption(50, 490, "Table 1. Left") + _boxed_grid(50, 500, 290, 800, "H I a b")
_RIGHT = _caption(310, 590, "Table 2. Right")


@pytest.mark.parametrize(
    ("first_page", "second_page", "rows"),
    [
        pytest.param(
            _LEFT + _RIGHT + _boxed_grid(310, 600, 550, 750, "J K c d"),
            _boxed_grid(50, 40, 290, 140, "H I x y"),
            {"1": ["H I", "a b", "x y"], "2": ["J K", "c d"]},
            id="left",
        ),
        pytest.param(
            _LEFT + _RIGHT + _boxed_grid(310, 600, 550, 750, "J K c d"),
            _boxed_grid(310, 40, 550, 140, "J K x y"),
            {"1": ["H I", "a b"], "2": ["J K", "c d", "x y"]},
            id="right",
        ),
        pytest.param(
            _LEFT + _RIGHT + _boxed_grid(310, 600, 550, 790, "J K c d"),
            _boxed_grid(50, 40, 290, 140, "H I x y")
            + _boxed_grid(310, 45, 550, 145, "J K z w"),
            {"1": ["H I", "a b", "x y"], "2": ["J K", "c d", "z w"]},
            id="both",
        ),
        pytest.param(
            _LEFT + _RIGHT + _boxed_grid(310, 600, 550, 790, "H I c d"),
            _boxed_grid(50, 40, 290, 140, "H I x y")
            + _boxed_grid(310, 45, 550, 145, "H I z w"),
            {"1": ["H I", "a b", "x y"], "2": ["H I", "c d", "z w"]},
            id="both-with-the-same-header",
        ),
        pytest.param(
            _LEFT + _RIGHT + _boxed_grid(310, 600, 550, 700, "H I c d"),
            _boxed_grid(310, 40, 550, 140, "H I x y"),
            {"1": ["H I", "a b", "x y"], "2": ["H I", "c d"]},
            id="same-header-first-table-is-lowest-in-the-other-column",
        ),
        pytest.param(
            _caption(50, 390, "Table 1. Left")
            + _boxed_grid(50, 400, 290, 650, "H I a b")
            + _RIGHT
            + _boxed_grid(310, 600, 550, 790, "H I c d"),
            _boxed_grid(50, 40, 290, 140, "H I x y"),
            {"1": ["H I", "a b", "x y"], "2": ["H I", "c d"]},
            id="same-header-first-table-is-in-the-same-column",
        ),
        pytest.param(
            # Table 1 ends between the caption and the grid of table 2.
            _caption(50, 390, "Table 1. Left")
            + _boxed_grid(50, 400, 290, 592, "H I a b")
            + _RIGHT
            + _boxed_grid(310, 600, 550, 790, "H I c d"),
            _boxed_grid(50, 40, 290, 140, "H I x y"),
            {"1": ["H I", "a b", "x y"], "2": ["H I", "c d"]},
            id="same-header-first-table-ends-beside-a-caption",
        ),
        pytest.param(
            _caption(50, 90, "Table 1. Top")
            + _boxed_grid(50, 100, 290, 300, "H I a b")
            + _RIGHT
            + _boxed_grid(310, 600, 550, 790, "H I c d"),
            _boxed_grid(50, 40, 290, 140, "H I x y"),
            {"1": ["H I", "a b"], "2": ["H I", "c d", "x y"]},
            id="same-header-first-table-ended-before-the-second",
        ),
        pytest.param(
            _LEFT
            + _RIGHT
            + _boxed_grid(310, 600, 550, 680, "J K c d")
            + _caption(310, 705, "Table 3. Last")
            + _boxed_grid(310, 715, 550, 795, "L M e f"),
            _boxed_grid(50, 40, 290, 140, "H I x y")
            + _boxed_grid(310, 45, 550, 145, "L M z w"),
            {
                "1": ["H I", "a b", "x y"],
                "2": ["J K", "c d"],
                "3": ["L M", "e f", "z w"],
            },
            id="three-tables",
        ),
        pytest.param(
            _LEFT
            + _RIGHT
            + _boxed_grid(310, 600, 550, 680, "J K c d")
            + _caption(310, 705, "Table 3. Last")
            + _boxed_grid(310, 715, 550, 795, "L M e f"),
            _boxed_grid(310, 40, 550, 140, "J K x y"),
            {"1": ["H I", "a b"], "2": ["J K", "c d", "x y"], "3": ["L M", "e f"]},
            id="three-tables-the-middle-one-continues",
        ),
        pytest.param(
            _LEFT + _RIGHT + _boxed_grid(310, 600, 550, 750, "J K c d"),
            _caption(50, 30, r"Table 1 \(continued\)")
            + _boxed_grid(50, 40, 290, 140, "H I x y"),
            {"1": ["H I", "a b", "x y"], "2": ["J K", "c d"]},
            id="left-with-a-continued-caption",
        ),
        pytest.param(
            _LEFT,
            _caption(50, 30, "Table 2. New")
            + _boxed_grid(50, 40, 290, 300, "J K c d")
            + _caption(310, 190, r"Table 1 \(continued\)")
            + _boxed_grid(310, 200, 550, 400, "H I x y"),
            {"1": ["H I", "a b", "x y"], "2": ["J K", "c d"]},
            id="continued-caption-low-in-the-other-column",
        ),
        pytest.param(
            _LEFT,
            _caption(50, 30, "Table 2. New")
            + _boxed_grid(50, 40, 290, 300, "J K c d")
            + _caption(310, 190, "Table 1.")
            + "310 442 240 200 re S\n"  # one cell: not the columns of table 1
            + _caption(320, 300, "Box"),
            {"1": ["H I", "a b"], "2": ["J K", "c d"]},
            id="repeated-number-over-another-grid",
        ),
        pytest.param(
            _LEFT + _RIGHT + _boxed_grid(310, 600, 550, 740, "H I c d"),
            _boxed_grid(50, 40, 290, 140, "H I x y")
            + _boxed_grid(310, 45, 550, 145, "H I z w"),
            {"1": ["H I", "a b", "x y"], "2": ["H I", "c d", "z w"]},
            id="both-with-the-same-header-cut-far-apart",
        ),
        pytest.param(
            _LEFT
            + _RIGHT
            + _boxed_grid(310, 600, 550, 680, "H I c d")
            + _caption(310, 705, "Table 3. Last")
            + _boxed_grid(310, 715, 550, 795, "H I e f"),
            _boxed_grid(50, 40, 290, 140, "H I x y")
            + _boxed_grid(310, 45, 550, 145, "H I z w"),
            {
                "1": ["H I", "a b", "x y"],
                "2": ["H I", "c d"],
                "3": ["H I", "e f", "z w"],
            },
            id="three-tables-with-the-same-header",
        ),
        pytest.param(
            _LEFT,
            _caption(50, 30, "Table 2. New")
            + _boxed_grid(50, 40, 290, 300, "J K c d")
            + _caption(310, 190, "Table 1.")
            + _boxed_grid(310, 200, 550, 400, "L M x y"),
            {"1": ["H I", "a b"], "2": ["J K", "c d"]},
            id="repeated-number-over-a-grid-with-another-header",
        ),
        pytest.param(
            _LEFT,
            _caption(50, 30, "Table 2. New")
            + _boxed_grid(50, 40, 290, 300, "J K c d")
            + _caption(310, 190, "Table 1. Left")
            + _boxed_grid(310, 200, 550, 400, "H I x y"),
            {"1": ["H I", "a b", "x y"], "2": ["J K", "c d"]},
            id="repeated-caption-over-the-same-header",
        ),
        pytest.param(
            _LEFT,
            _caption(50, 30, "Table 2. New")
            + _boxed_grid(50, 40, 290, 300, "J K c d")
            + _caption(310, 190, r"Table 1 \(continued\)")
            + _boxed_grid(310, 200, 550, 400, "v w x y"),
            {"1": ["H I", "a b", "v w", "x y"], "2": ["J K", "c d"]},
            id="continued-caption-without-a-repeated-header",
        ),
        pytest.param(
            _LEFT,
            _caption(50, 30, "Table 2. New")
            + _boxed_grid(50, 40, 290, 300, "J K c d")
            + _caption(310, 190, "Table 1. Left")
            + _boxed_grid(310, 200, 550, 400, "v w x y"),
            {"1": ["H I", "a b", "v w", "x y"], "2": ["J K", "c d"]},
            id="repeated-caption-without-a-repeated-header",
        ),
        pytest.param(
            _LEFT,
            _caption(310, 30, r"Table 1 \(continued\)")
            + _boxed_grid(310, 40, 550, 140, "H I x y")
            + _caption(50, 50, r"Table 1 \(continued\)")
            + _boxed_grid(50, 60, 290, 700, "H I v w")
            + _caption(310, 290, "Table 1. Other")
            + _boxed_grid(310, 300, 550, 400, "J K c d"),
            {"1": ["H I", "a b", "v w", "x y"]},
            id="repeated-number-after-two-continued-parts",
        ),
    ],
)
def test_continues_tables_from_a_page_with_two_columns(
    tmp_path: Path, first_page: str, second_page: str, rows: dict[str, list[str]]
):
    pdf = tmp_path / "paper.pdf"
    _pages_pdf(pdf, first_page, second_page)

    tables = read_paper_pdf(pdf).tables

    assert {
        number: [" ".join(map(str, row)) for row in table.rows]
        for number, table in tables.items()
    } == rows


@pytest.mark.parametrize(
    ("first", "second", "rows", "spans"),
    [
        pytest.param(
            "Group Score Name Mean a b",
            "Group Score Name Mean c d",
            ["Group Score", "Name Mean", "a b", "c d"],
            (),
            id="two-rows",
        ),
        pytest.param(
            "Group Score - Mean a b",
            "Group Score - Mean c d",
            ["Group Score", "None Mean", "a b", "c d"],
            ((0, 0, 1, 0),),
            id="cell-merged-downward",
        ),
        pytest.param(
            # The merged cell reaches a row of the part, so no row can go.
            "Group Score - Mean a b",
            "Group Score - Other c d",
            ["Group Score", "None Mean", "a b", "Group Score", "None Other", "c d"],
            ((0, 0, 1, 0), (3, 0, 4, 0)),
            id="merged-cell-over-another-row",
        ),
        pytest.param(
            "H I a b",
            "H I a b",
            ["H I", "a b", "a b"],
            (),
            id="only-row-of-the-part-is-the-same",
        ),
        pytest.param(
            "Group Score A 10 B 20",
            "Group Score A 10 C 30",
            ["Group Score", "A 10", "B 20", "A 10", "C 30"],
            (),
            id="first-row-of-data-is-the-same",
        ),
        pytest.param(
            "Group Score A -.45** B .20",
            "Group Score A -.45** C .30",
            ["Group Score", "A -.45**", "B .20", "A -.45**", "C .30"],
            (),
            id="first-row-of-data-is-the-same-without-a-leading-zero",
        ),
        pytest.param(
            "Group Score - 2019 a b",
            "Group Score - 2019 c d",
            ["Group Score", "None 2019", "a b", "c d"],
            ((0, 0, 1, 0),),
            id="number-beside-a-cell-merged-downward",
        ),
    ],
)
def test_repeated_header_rows_are_dropped_from_the_next_part(
    tmp_path: Path,
    first: str,
    second: str,
    rows: list[str],
    spans: tuple[tuple[int, int, int, int], ...],
):
    pdf = tmp_path / "paper.pdf"
    _pages_pdf(
        pdf,
        _caption(50, 490, "Table 1. Wide") + _boxed_grid(50, 500, 545, 800, first),
        _caption(50, 30, r"Table 1 \(continued\)")
        + _boxed_grid(50, 40, 545, 190, second),
    )

    table = read_paper_pdf(pdf).tables["1"]

    assert [" ".join(map(str, row)) for row in table.rows] == rows
    assert table.spans == spans


@pytest.mark.parametrize(
    ("first_page", "part"),
    [
        pytest.param(
            _caption(50, 90, "Table 1. Top")
            + _boxed_grid(50, 100, 545, 300, "H I a b")
            + _caption(50, 490, "Table 2. Last")
            + _boxed_grid(50, 500, 545, 800, "J K e f"),
            _boxed_grid(50, 40, 545, 140, "H I x y"),
            id="one-column",
        ),
        pytest.param(
            # Table 2 also goes on in the right column, where table 1 is not.
            _caption(50, 90, "Table 1. Top")
            + _boxed_grid(50, 100, 290, 300, "H I a b")
            + _caption(50, 490, "Table 2. Last")
            + _boxed_grid(50, 500, 290, 800, "J K e f")
            + _caption(310, 30, r"Table 2 \(continued\)")
            + _boxed_grid(310, 40, 550, 140, "J K g h"),
            _boxed_grid(50, 40, 290, 140, "H I x y"),
            id="next-table-goes-on-in-the-other-column",
        ),
    ],
)
def test_untitled_grid_does_not_join_a_table_that_ended(
    tmp_path: Path, first_page: str, part: str
):
    pdf = tmp_path / "paper.pdf"
    _pages_pdf(pdf, first_page, part)

    paper = read_paper_pdf(pdf)

    assert paper.tables["1"].rows == [["H", "I"], ["a", "b"]]
    # The grid is in no table, so its text must stay in the paper.
    assert list(paper.table_boxes) == [1]


def test_captioned_part_joins_a_table_that_stands_above_another(tmp_path: Path):
    pdf = tmp_path / "paper.pdf"
    _pages_pdf(
        pdf,
        _caption(50, 90, "Table 1. Top")
        + _boxed_grid(50, 100, 545, 300, "H I a b")
        + _caption(50, 490, "Table 2. Last")
        + _boxed_grid(50, 500, 545, 800, "J K e f"),
        _caption(50, 30, r"Table 1 \(continued\)")
        + _boxed_grid(50, 40, 545, 140, "H I x y"),
    )

    assert read_paper_pdf(pdf).tables["1"].rows[-1] == ["x", "y"]


@pytest.mark.parametrize(
    "caption",
    [
        "Table 1. Appendix",
        "Table 1. Left over",
        "Table 1. Predictors of treatment continuation",
        "Table 1. Initiation, continuation",
        "Table 1. Schools where the study continued",
        r"Table 1. Rates \(treatment continuation\)",
    ],
)
def test_restarted_number_on_the_next_page_is_an_error(tmp_path: Path, caption: str):
    pdf = tmp_path / "paper.pdf"
    _pages_pdf(
        pdf,
        _LEFT,
        _caption(50, 30, caption) + _boxed_grid(50, 40, 290, 140, "X Y c d"),
    )

    with pytest.raises(ValueError, match="표 1 번호가 중복"):
        read_paper_pdf(pdf)


@pytest.mark.parametrize(
    ("caption", "cells"),
    [
        pytest.param(r"Table 1 \(continued\)", "v w x y", id="mark"),
        pytest.param(r"Table 1. Left \(continued\)", "v w x y", id="mark-at-the-end"),
        pytest.param("Table 1. Continued", "v w x y", id="mark-for-a-caption"),
        # The standard encoding shows this apostrophe as a curly one.
        pytest.param(r"Table 1. Left \(cont'd\)", "v w x y", id="short-mark"),
        pytest.param("Table 1. Left continued", "v w x y", id="mark-without-a-sign"),
        pytest.param(r"Table 1. Left \(continuation\)", "v w x y", id="noun"),
        pytest.param("Table 1. Other - continued", "v w x y", id="mark-after-a-dash"),
        pytest.param("Table 1. Left, contd.", "v w x y", id="short-mark-in-one-word"),
        pytest.param(
            r"Table 1. Left \(continued from p. 3\)", "v w x y", id="mark-with-p"
        ),
        pytest.param(r"Table 1. Left \(concluded\)", "v w x y", id="last-part"),
        pytest.param(
            "Table 1 - continued from previous page", "v w x y", id="mark-with-page"
        ),
        pytest.param("Table 1. Left", "v w x y", id="same-caption"),
        pytest.param("Table 1", "v w x y", id="bare-number"),
        pytest.param("Table 1. Other", "H I x y", id="same-header"),
    ],
)
def test_captioned_part_on_the_next_page_joins(
    tmp_path: Path, caption: str, cells: str
):
    pdf = tmp_path / "paper.pdf"
    _pages_pdf(
        pdf, _LEFT, _caption(50, 30, caption) + _boxed_grid(50, 40, 290, 140, cells)
    )

    (table,) = read_paper_pdf(pdf).tables.values()

    assert table.caption == "Left"
    assert table.rows[-1] == ["x", "y"]


def test_part_after_a_caption_continued_on_the_next_page_joins(tmp_path: Path):
    pdf = tmp_path / "paper.pdf"
    _pages_pdf(
        pdf,
        _caption(50, 490, r"Table 1. Left \(continued on next page\)")
        + _boxed_grid(50, 500, 290, 800, "H I a b"),
        _caption(50, 30, "Table 1. Left") + _boxed_grid(50, 40, 290, 140, "v w x y"),
    )

    assert read_paper_pdf(pdf).tables["1"].rows[-1] == ["x", "y"]


def test_number_repeated_in_the_other_column_does_not_fail_the_paper(tmp_path: Path):
    pdf = tmp_path / "paper.pdf"
    _one_page_pdf(
        pdf,
        _LEFT
        + _caption(310, 590, "Table 1. Other")
        + _boxed_grid(310, 600, 550, 750, "J K c d"),
    )

    paper = read_paper_pdf(pdf)

    # The other grid is left out of the table, so its text must stay in the paper.
    assert paper.tables["1"].rows == [["H", "I"], ["a", "b"]]
    assert len(paper.table_boxes[1]) == 1


@pytest.mark.parametrize(
    "right",
    [
        pytest.param("", id="alone"),
        pytest.param(
            _caption(310, 30, r"Table 1 \(continued\)")
            + _boxed_grid(310, 40, 550, 90, "H I c d"),
            id="continued-part-ends-above",
        ),
        pytest.param(
            _caption(310, 340, r"Table 1 \(continued\)")
            + _boxed_grid(310, 350, 550, 750, "H I c d"),
            id="continued-part-ends-below",
        ),
    ],
)
def test_number_repeated_in_the_same_column_is_an_error(tmp_path: Path, right: str):
    pdf = tmp_path / "paper.pdf"
    stream = (
        _caption(50, 90, "Table 1. Top")
        + _boxed_grid(50, 100, 290, 300, "J K a b")
        + _LEFT
        + right
    )
    _one_page_pdf(pdf, stream)

    with pytest.raises(ValueError, match="표 1 번호가 중복"):
        read_paper_pdf(pdf)


_CONTINUED = r"Table 1 \(continued\)"
_TALLER = _caption(310, 240, "Table 2. Right") + _boxed_grid(
    310, 250, 550, 700, "J K e f"
)


@pytest.mark.parametrize(
    "pages",
    [
        pytest.param(
            [
                _caption(50, 90, "Table 1. Top")
                + _boxed_grid(50, 100, 290, 200, "H I a b")
            ],
            id="new-table",
        ),
        pytest.param(
            [
                _LEFT,
                _caption(50, 30, _CONTINUED) + _boxed_grid(50, 40, 290, 140, "H I x y"),
            ],
            id="continued-part",
        ),
        pytest.param(
            [_LEFT, _boxed_grid(50, 40, 290, 140, "H I x y")], id="captionless-part"
        ),
    ],
)
def test_number_repeated_in_the_same_column_beside_a_taller_grid_is_an_error(
    tmp_path: Path, pages: list[str]
):
    pdf = tmp_path / "paper.pdf"
    other = _caption(50, 390, "Table 1. Other") + _boxed_grid(
        50, 400, 290, 500, "L M c d"
    )
    _pages_pdf(pdf, *pages[:-1], pages[-1] + _TALLER + other)

    with pytest.raises(ValueError, match="표 1 번호가 중복"):
        read_paper_pdf(pdf)


@pytest.mark.parametrize(
    "part",
    [
        pytest.param(
            _caption(50, 30, _CONTINUED) + _boxed_grid(50, 40, 290, 140, "H I x y"),
            id="captioned-part",
        ),
        pytest.param(_boxed_grid(50, 40, 290, 140, "H I x y"), id="captionless-part"),
    ],
)
def test_number_repeated_below_a_continued_part_is_an_error(tmp_path: Path, part: str):
    pdf = tmp_path / "paper.pdf"
    appendix = _caption(50, 290, "Table 1. Appendix") + _boxed_grid(
        50, 300, 290, 400, "H I c d"
    )
    _pages_pdf(pdf, _LEFT, part + appendix)

    with pytest.raises(ValueError, match="표 1 번호가 중복"):
        read_paper_pdf(pdf)


@pytest.mark.parametrize(
    ("right", "rows"),
    [
        pytest.param(
            _caption(310, 590, _CONTINUED) + _boxed_grid(310, 600, 550, 750, "H I c d"),
            ["H I", "a b", "c d"],
            id="lower",
        ),
        pytest.param(
            _caption(310, 390, _CONTINUED) + _boxed_grid(310, 400, 550, 750, "H I c d"),
            ["H I", "a b", "c d"],
            id="higher",
        ),
        pytest.param(
            _caption(310, 30, _CONTINUED) + _boxed_grid(310, 40, 550, 140, "H I c d"),
            ["H I", "a b", "c d"],
            id="at-the-top",
        ),
        pytest.param(
            _caption(310, 390, _CONTINUED) + _boxed_grid(310, 400, 550, 750, "v w c d"),
            ["H I", "a b", "v w", "c d"],
            id="higher-without-a-repeated-header",
        ),
        pytest.param(
            _caption(310, 390, "Table 1. Left")
            + _boxed_grid(310, 400, 550, 750, "v w c d"),
            ["H I", "a b", "v w", "c d"],
            id="higher-with-the-same-caption",
        ),
        pytest.param(
            _caption(310, 390, "Table 1. Left continued")
            + _boxed_grid(310, 400, 550, 750, "v w c d"),
            ["H I", "a b", "v w", "c d"],
            id="higher-with-a-mark-without-a-sign",
        ),
        pytest.param(
            _caption(310, 590, "Table 1. Left")
            + _boxed_grid(310, 600, 550, 750, "v w c d"),
            ["H I", "a b", "v w", "c d"],
            id="lower-with-the-same-caption",
        ),
    ],
)
def test_joins_a_table_that_goes_on_in_the_other_column(
    tmp_path: Path, right: str, rows: list[str]
):
    pdf = tmp_path / "paper.pdf"
    _one_page_pdf(pdf, _LEFT + right)

    paper = read_paper_pdf(pdf)

    assert list(paper.tables) == ["1"]
    assert paper.tables["1"].caption == "Left"
    assert [" ".join(map(str, row)) for row in paper.tables["1"].rows] == rows
    assert [round(box[0]) for box in paper.table_boxes[1]] == [50, 310]


@pytest.mark.parametrize(
    ("stream", "rows"),
    [
        pytest.param(
            _LEFT + _boxed_grid(310, 40, 550, 140, "H I c d"),
            {"1": ["H I", "a b", "c d"]},
            id="same-header",
        ),
        pytest.param(
            _LEFT + _boxed_grid(310, 40, 550, 140, "X Y c d"),
            {"1": ["H I", "a b"]},
            id="another-header",
        ),
        pytest.param(
            _LEFT + _boxed_grid(310, 400, 550, 500, "H I c d"),
            {"1": ["H I", "a b"]},
            id="low-in-the-column",
        ),
        pytest.param(
            _caption(50, 190, "Table 1. Top")
            + _boxed_grid(50, 200, 290, 300, "H I a b")
            + _caption(50, 490, "Table 2. Last")
            + _boxed_grid(50, 500, 290, 800, "J K e f")
            + _boxed_grid(310, 40, 550, 140, "H I c d"),
            {"1": ["H I", "a b"], "2": ["J K", "e f"]},
            id="header-of-a-table-that-is-not-the-last",
        ),
        pytest.param(
            _caption(50, 190, "Table 1. Top")
            + _boxed_grid(50, 200, 290, 300, "H I a b")
            + _caption(50, 490, "Table 2. Last without borders")
            + _boxed_grid(310, 40, 550, 140, "H I c d"),
            {"1": ["H I", "a b"]},
            id="after-a-table-without-a-grid",
        ),
        pytest.param(
            _LEFT
            + _boxed_grid(310, 40, 550, 140, "H I c d")
            + _RIGHT
            + _boxed_grid(310, 600, 550, 790, "J K e f"),
            {"1": ["H I", "a b", "c d"], "2": ["J K", "e f"]},
            id="above-another-table",
        ),
        pytest.param(
            _caption(50, 25, "Table 2. Top")
            + _boxed_grid(50, 35, 290, 200, "J K a b")
            + _caption(50, 490, "Table 1. Last")
            + _boxed_grid(50, 500, 290, 800, "H I c d")
            + _caption(310, 50, "Table 2. Other")
            + _boxed_grid(310, 60, 550, 140, "H I x y"),
            {"2": ["J K", "a b"], "1": ["H I", "c d"]},
            id="under-a-caption-with-a-repeated-number",
        ),
    ],
)
def test_joins_a_captionless_part_at_the_top_of_the_other_column(
    tmp_path: Path, stream: str, rows: dict[str, list[str]]
):
    pdf = tmp_path / "paper.pdf"
    _one_page_pdf(pdf, stream)

    tables = read_paper_pdf(pdf).tables

    assert {
        number: [" ".join(map(str, row)) for row in table.rows]
        for number, table in tables.items()
    } == rows


@pytest.mark.parametrize(
    ("bottom", "rows"),
    [
        pytest.param(800, {"1": 2, "2": 3}, id="cut-at-the-column-end"),
        pytest.param(500, {"1": 3, "2": 2}, id="ended-above"),
    ],
)
def test_captionless_part_goes_on_from_the_table_that_was_cut(
    tmp_path: Path, bottom: int, rows: dict[str, int]
):
    pdf = tmp_path / "paper.pdf"
    _pages_pdf(
        pdf,
        _caption(310, 490, "Table 1. Before")
        + _boxed_grid(310, 500, 550, 800, "H I a b"),
        _caption(50, 390, "Table 2. New")
        + _boxed_grid(50, 400, 290, bottom, "H I c d")
        + _boxed_grid(310, 40, 550, 140, "H I x y"),
    )

    tables = read_paper_pdf(pdf).tables

    assert {number: len(table.rows) for number, table in tables.items()} == rows


def test_table_after_a_joined_one_continues_on_the_next_page(tmp_path: Path):
    pdf = tmp_path / "paper.pdf"
    _pages_pdf(
        pdf,
        _LEFT
        + _caption(310, 30, _CONTINUED)
        + _boxed_grid(310, 40, 550, 140, "H I c d")
        + _RIGHT
        + _boxed_grid(310, 600, 550, 790, "H I e f"),
        _boxed_grid(50, 40, 290, 140, "H I x y"),
    )

    tables = read_paper_pdf(pdf).tables

    assert tables["1"].rows == [["H", "I"], ["a", "b"], ["c", "d"]]
    assert tables["2"].rows == [["H", "I"], ["e", "f"], ["x", "y"]]


def _squeezed(text: str) -> str:
    """Drop whitespace so wrapped console log lines still match."""
    return "".join(text.split())


@pytest.mark.parametrize(
    ("tables", "message"),
    [
        ("[]", "표 파일은 표 번호를 키로 하는 JSON 객체여야 합니다."),
        ('{"1": []}', "표 1 항목은 JSON 객체여야 합니다."),
        ('{"1": {"rows": [["a", "b"], ["c"]]}}', "표 1의 rows는 직사각형 배열이어야"),
        ('{"1": {"rows": [["a"]], "note": 3}}', "표 1의 rows는 직사각형 배열이어야"),
        (
            '{"1": {"rows": [["단계", null], ["1", "학습"]]}}',
            "표 1의 행·열 수와 병합된 셀 위치가 원본 PDF와 다릅니다.",
        ),
        (
            '{"1": {"rows": [["단계", "활동"], ["1", " "]]}}',
            "표 1에 원문이 있는 셀이 비어 있습니다.",
        ),
        (
            '{"2": {"rows": [["a", null]]}}',
            "표 2의 셀 경계를 PDF에서 확인할 수 없습니다.",
        ),
        ('{"3": {"rows": [["a"]]}}', "원문에서 표 번호를 확인할 수 없습니다. 3"),
        # Every entry is checked before any table number is.
        (
            '{"3": {"rows": [["a"]]}, "1": {"rows": [["x"]]}}',
            "표 1의 행·열 수와 병합된 셀 위치가 원본 PDF와 다릅니다.",
        ),
    ],
)
def test_export_rejects_translated_tables_the_pdf_cannot_hold(
    inputs: tuple[Path, Path, Path],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    tables: str,
    message: str,
) -> None:
    pdf, source, korean = inputs
    path = tmp_path / "tables.json"
    path.write_text(tables, encoding="utf-8")
    assert (
        main(["hwpx", str(pdf), str(source), str(korean), "--tables", str(path)]) == 1
    )
    assert _squeezed(message) in _squeezed(capsys.readouterr().out)
    assert not korean.with_suffix(".hwpx").exists()


def test_untranslated_table_keeps_english_cells_with_a_warning(
    inputs: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    pdf, source, korean = inputs
    assert main(["hwpx", str(pdf), str(source), str(korean)]) == 0
    assert _squeezed("원문 셀을 넣습니다. 표 1") in _squeezed(capsys.readouterr().out)
    _, section = _parts(korean.with_suffix(".hwpx"))
    table = _find(section, ".//{*}tbl[@repeatHeader='1']")
    assert [_text(cell) for cell in table.findall(".//{*}tc")] == [
        "Step",
        "Action",
        "1",
        "Learn",
    ]


@pytest.mark.parametrize(
    ("caption", "note", "shown"),
    [
        ("JSON 제목", "JSON 주.", ("표 1. JSON 제목", "주. JSON 주.")),
        ("", "", ("표 1. Learning plan", "주. Source note. This note continues.")),
    ],
)
def test_table_without_a_caption_block_takes_json_then_pdf_caption_and_note(
    inputs: tuple[Path, Path, Path],
    tmp_path: Path,
    caption: str,
    note: str,
    shown: tuple[str, str],
) -> None:
    pdf, source, korean = inputs
    for path, cut in ((source, "Table 1."), (korean, "표 1:")):
        text = path.read_text(encoding="utf-8")
        path.write_text(text[: text.index(cut)], encoding="utf-8")
    tables = tmp_path / "tables.json"
    tables.write_text(
        json.dumps(
            {
                "1": {
                    "caption": caption,
                    "rows": [["단계", "활동"], ["1", "학습"]],
                    "note": note,
                }
            }
        ),
        encoding="utf-8",
    )
    assert (
        main(["hwpx", str(pdf), str(source), str(korean), "--tables", str(tables)]) == 0
    )
    _, section = _parts(korean.with_suffix(".hwpx"))
    body = [_text(p) for p in section.findall("{*}p")]
    anchor = next(
        i
        for i, p in enumerate(section.findall("{*}p"))
        if p.find(".//{*}tbl[@repeatHeader='1']") is not None
    )
    assert (body[anchor - 1], body[anchor + 1]) == shown
    assert "단계" in body[anchor]
