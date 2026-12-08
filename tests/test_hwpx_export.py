"""Exercise native HWPX export through the public CLI."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest

from src.main import main

if TYPE_CHECKING:
    from pathlib import Path


def _pdf(path: Path) -> None:
    """Write a small text-layer PDF with one ruled table and a reference list."""
    lines = [
        (760, "Learning Again"),
        (740, "Jane Example"),
        (720, "1 Example University"),
        (700, "Example Handbook"),
        (680, "DOI: 10.5555/example"),
        (660, "Pages: 452-452"),
        (640, "Copyright 2025 CC BY 4.0"),
        (610, "Introduction"),
        (590, "1. Learning Processes"),
        (570, "1.1 First steps"),
        (550, "1.1.1 An example"),
        (520, "Table 1. Learning plan"),
        (435, "Note. Source note."),
        (400, "References"),
        (380, "Example, J. (2020). Learning to learn."),
        (365, "Example Press."),
        (345, "[2] Other, P. Work in progress."),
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
    elements = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        f"<< /Length {len(stream)} >>\nstream\n{stream}endstream".encode(),
        b"<< /Title (Learning Again) /Author (Jane Example) "
        b"/Publication (Example Handbook) /Affiliation (Example University) >>",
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
    pdf += f"trailer\n<< /Size {len(offsets)} /Root 1 0 R /Info 6 0 R >>\n".encode()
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
    assert extracted["1"]["note"] == "Source note."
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
    assert _find(body_style, ".//{*}lineSpacing").attrib["value"] == "200"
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
    assert "Example(2025)" in _text(_find(section, ".//{*}header"))
    _assert_native_tables(section, styles)


def _assert_native_tables(section: ET.Element, styles: dict[str, ET.Element]) -> None:
    native_tables = section.findall(".//{*}tbl")
    bibliography_box, table = native_tables
    bibliography_box_height = int(
        _find(bibliography_box, ".//{*}cellSz").attrib["height"]
    )
    minimum_ten_line_height = 13_500
    assert bibliography_box_height >= minimum_ten_line_height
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
    assert _text(body[anchor + 1]) == "주. 표의 출처."


def test_export_rejects_misalignment_before_creating_a_file(
    inputs: tuple[Path, Path, Path],
) -> None:
    pdf, source, korean = inputs
    korean.write_text("p.453\n번역\n", encoding="utf-8")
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
