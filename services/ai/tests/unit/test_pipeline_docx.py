"""Unit tests for DOCX text extraction."""
import time
from copy import deepcopy

import pytest
from docx import Document
from docx.enum.style import WD_STYLE_TYPE

from app.workers.pipeline import build_parent_child_chunks, filter_chunks, parse_docx_pages


def _parsed_text(document, tmp_path) -> str:
    path = tmp_path / "lecture.docx"
    document.save(path)
    [page], _ = parse_docx_pages(str(path))
    return page["text"]


@pytest.mark.unit
def test_docx_tables_are_kept_in_document_order(tmp_path):
    document = Document()
    document.add_heading("Address types", level=1)
    document.add_paragraph("Before the table.")
    table = document.add_table(rows=3, cols=2)
    for row, cells in zip(table.rows, [("Type", "Prefix"), ("P2TR", "bc1p"), ("", "bc1q\nlowercase")]):
        for cell, text in zip(row.cells, cells):
            cell.text = text
    document.add_paragraph("After the table.")
    path = tmp_path / "tables.docx"
    document.save(path)

    [page], _ = parse_docx_pages(str(path))

    assert page["text"] == (
        "# Address types\n\nBefore the table.\n\n"
        "| Type | Prefix |\n| P2TR | bc1p |\n|  | bc1q lowercase |\n\n"
        "After the table."
    )
    _, children, _ = build_parent_child_chunks([page], "doc")
    [chunk] = filter_chunks(children)
    assert (chunk["chunk_type"], chunk["citation_section"]) == ("table", "Address types")
    assert "| P2TR | bc1p |" in chunk["text"]


@pytest.mark.unit
def test_docx_headings_are_kept_whatever_the_style_of_the_text(tmp_path):
    document = Document()
    document.add_heading("Keys", level=2)
    document.add_paragraph("No style.")
    document.add_paragraph("Listed.", style="List Bullet")
    document.add_paragraph("Unknown style.")._p.style = "Missing"
    path = tmp_path / "styles.docx"
    document.save(path)

    [page], _ = parse_docx_pages(str(path))

    assert page["text"] == "## Keys\n\nNo style.\n\nListed.\n\nUnknown style."


@pytest.mark.unit
def test_docx_with_many_paragraphs_is_read_in_seconds(tmp_path):
    document = Document()
    paragraph = document.add_paragraph("A line.")._p
    for _ in range(40_000):
        paragraph.addnext(deepcopy(paragraph))
    path = tmp_path / "long.docx"
    document.save(path)

    start = time.perf_counter()
    [page], _ = parse_docx_pages(str(path))

    assert page["text"].count("A line.") == 40_001
    assert time.perf_counter() - start < 10  # under one second on a laptop


@pytest.mark.unit
@pytest.mark.parametrize("style", ["Heading Appendix", "Heading 10000"])
def test_docx_heading_style_without_a_level_of_word_is_level_two(tmp_path, style):
    document = Document()
    document.styles.add_style(style, WD_STYLE_TYPE.PARAGRAPH)
    document.add_paragraph("Appendix", style)

    assert _parsed_text(document, tmp_path) == "## Appendix"


@pytest.mark.unit
def test_docx_text_of_a_merged_cell_is_kept_once(tmp_path):
    document = Document()
    table = document.add_table(3, 3)
    for number, cell in enumerate(table._cells):
        cell.text = str(number)
    table.cell(0, 0).merge(table.cell(0, 1)).text = "wide"
    table.cell(1, 0).merge(table.cell(2, 0)).text = "tall"

    assert _parsed_text(document, tmp_path) == "| wide |  | 2 |\n| tall | 4 | 5 |\n|  | 7 | 8 |"


@pytest.mark.unit
def test_docx_cell_cannot_be_wider_than_a_table_of_word(tmp_path):
    document = Document()
    cell = document.add_table(1, 1).cell(0, 0)
    cell.text = "wide"
    cell._tc.grid_span = 100_000

    text = _parsed_text(document, tmp_path)

    assert (text.count("wide"), text.count("|")) == (1, 64)


@pytest.mark.unit
def test_docx_cell_can_be_merged_over_many_rows(tmp_path):
    document = Document()
    table = document.add_table(1, 1)
    table.cell(0, 0).text = "tall"
    table.cell(0, 0)._tc.vMerge = "restart"
    row = deepcopy(table._tbl.tr_lst[0])
    row.tc_lst[0].vMerge = "continue"
    for _ in range(1500):
        table._tbl.append(deepcopy(row))

    assert _parsed_text(document, tmp_path) == "| tall |"


@pytest.mark.unit
def test_docx_text_of_a_table_inside_a_cell_is_kept(tmp_path):
    document = Document()
    cell = document.add_table(1, 2).cell(0, 0)
    cell.text = "Outer"
    inner = cell.add_table(1, 2)
    inner.cell(0, 0).text = "left"
    inner.cell(0, 1).text = "right"

    assert _parsed_text(document, tmp_path) == "| Outer left right |  |"
