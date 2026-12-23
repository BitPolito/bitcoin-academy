"""Unit tests for DOCX text extraction."""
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
