"""Unit tests for DOCX text extraction."""
import time
from copy import deepcopy

import pytest
from docx import Document

from app.workers.pipeline import build_parent_child_chunks, filter_chunks, parse_docx_pages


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
