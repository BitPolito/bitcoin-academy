"""Unit tests for PPTX text extraction and file-type-aware empty-text errors (Issue #297)."""
from copy import deepcopy
from pathlib import Path

import pytest
from pptx import Presentation
from pptx.util import Inches

from app.workers.pipeline import (
    NO_TEXT_ERROR,
    _has_extracted_text,
    _no_text_error_for_ext,
    build_parent_child_chunks,
    filter_chunks,
    parse_pptx_pages,
)


@pytest.mark.unit
def test_parse_pptx_pages_extracts_ordinary_text_boxes(tmp_path):
    """Slides with zero placeholders and only ordinary text boxes must extract text and slide numbers."""
    prs = Presentation()
    blank_layout = prs.slide_layouts[6]

    slide1 = prs.slides.add_slide(blank_layout)
    tb1 = slide1.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1))
    tb1.text_frame.text = "Bitcoin uses proof-of-work to order transactions."

    slide2 = prs.slides.add_slide(blank_layout)
    tb2 = slide2.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1))
    tb2.text_frame.text = "UTXOs represent unspent transaction outputs."

    pptx_path = tmp_path / "textboxes_only.pptx"
    prs.save(pptx_path)

    pages, slide_count = parse_pptx_pages(str(pptx_path))

    assert slide_count == 2
    assert len(pages) == 2
    assert pages[0]["page"] == 1
    assert "Bitcoin uses proof-of-work to order transactions." in pages[0]["text"]
    assert pages[1]["page"] == 2
    assert "UTXOs represent unspent transaction outputs." in pages[1]["text"]


@pytest.mark.unit
def test_parse_pptx_pages_deduplicates_title_and_reads_notes(tmp_path):
    """Standard title + body placeholders should not duplicate the title, and speaker notes are kept."""
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "Merkle Trees"
    slide.placeholders[1].text = "Hash trees enable SPV proofs."
    slide.notes_slide.notes_text_frame.text = "Mention O(log n) verification."

    pptx_path = tmp_path / "standard_layout.pptx"
    prs.save(pptx_path)

    pages, slide_count = parse_pptx_pages(str(pptx_path))

    assert slide_count == 1
    assert pages[0]["page"] == 1
    assert pages[0]["text"].count("Merkle Trees") == 1
    assert "Hash trees enable SPV proofs." in pages[0]["text"]
    assert "*Notes: Mention O(log n) verification.*" in pages[0]["text"]


@pytest.mark.unit
def test_parse_pptx_pages_extracts_aligned_markdown_tables(tmp_path):
    """Tables emit pipe-delimited rows and preserve empty cells for column alignment."""
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    table = slide.shapes.add_table(3, 2, Inches(1), Inches(1), Inches(5), Inches(2)).table
    table.cell(0, 0).text = "Metric"
    table.cell(0, 1).text = "Value"
    table.cell(1, 0).text = "Block Interval"
    table.cell(1, 1).text = "10 minutes"
    table.cell(2, 0).text = ""
    table.cell(2, 1).text = "21M BTC"

    pptx_path = tmp_path / "table_slide.pptx"
    prs.save(pptx_path)

    pages, _ = parse_pptx_pages(str(pptx_path))

    assert "| Metric | Value |" in pages[0]["text"]
    assert "| Block Interval | 10 minutes |" in pages[0]["text"]
    assert "|  | 21M BTC |" in pages[0]["text"]


@pytest.mark.unit
def test_pptx_table_only_slide_survives_chunk_filtering(tmp_path):
    """A slide containing only a small 3x2 table is classified as a table block and survives filtering."""
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    table = slide.shapes.add_table(3, 2, Inches(1), Inches(1), Inches(5), Inches(2)).table
    table.cell(0, 0).text = "Metric"
    table.cell(0, 1).text = "Value"
    table.cell(1, 0).text = "Interval"
    table.cell(1, 1).text = "10 min"
    table.cell(2, 0).text = "Cap"
    table.cell(2, 1).text = "21M"

    pptx_path = tmp_path / "table_only.pptx"
    prs.save(pptx_path)

    pages, _ = parse_pptx_pages(str(pptx_path))
    _, raw_children, _ = build_parent_child_chunks(pages, "doc-table")
    chunks = filter_chunks(raw_children)

    assert len(chunks) == 1
    assert chunks[0]["chunk_type"] == "table"
    assert "| Metric | Value |" in chunks[0]["text"]


def _slide_chunks(path) -> list[dict]:
    pages, _ = parse_pptx_pages(str(path))
    _, children, _ = build_parent_child_chunks(pages, "deck", is_slides=True)
    return filter_chunks(children, is_slides=True)


@pytest.mark.unit
def test_every_short_slide_of_a_real_deck_is_indexed_under_its_own_number():
    deck = Path(__file__).resolve().parents[4] / "docs/src/bitcoin_creative_commons_en.pptx"

    chunks = _slide_chunks(deck)

    assert [(c["citation_page"], c["citation_section"]) for c in chunks] == [
        (1, "Bitcoin — Course Introduction"),
        (2, "What is Bitcoin?"),
        (3, "The Double-Spending Problem"),
        (4, "Proof of Work"),
        (5, "Summary"),
    ]
    assert "peer-to-peer electronic cash" in chunks[1]["text"]
    assert "wallets and key management" in chunks[4]["text"]


@pytest.mark.unit
def test_slides_with_only_a_title_or_a_footer_are_not_indexed(tmp_path):
    prs = Presentation()
    layout = prs.slide_layouts[1]
    for title, body in [
        ("A long section title that says nothing else", ""),
        ("Thank you", "Questions?"),
        ("Supply cap", "21 million BTC"),
    ]:
        slide = prs.slides.add_slide(layout)
        slide.shapes.title.text = title
        slide.placeholders[1].text = body
        for footer in list(layout.placeholders)[2:]:  # date, footer, slide number
            slide.shapes._spTree.append(deepcopy(footer._element))
            slide.shapes[-1].text_frame.text = "BitPolito Academy Bitcoin course"
    path = tmp_path / "deck.pptx"
    prs.save(path)

    [chunk] = _slide_chunks(path)

    assert chunk["citation_page"] == 3
    assert chunk["text"] == "## Supply cap\n\n21 million BTC"


@pytest.mark.unit
def test_short_pptx_slides_distinguished_from_empty_presentation(tmp_path):
    """Slides with too little text trigger an insufficient-text error, while blank slides report no text."""
    short_prs = Presentation()
    for _ in range(3):
        slide = short_prs.slides.add_slide(short_prs.slide_layouts[6])
        tb = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1))
        tb.text_frame.text = "Any questions?"
    short_path = tmp_path / "short_slides.pptx"
    short_prs.save(short_path)

    short_pages, _ = parse_pptx_pages(str(short_path))
    assert _slide_chunks(short_path) == []
    assert _has_extracted_text(short_pages, ".pptx") is True
    short_err = _no_text_error_for_ext(".pptx", filtered_out=True)
    assert "too little text" in short_err.lower()
    assert "minimum 3 words" in short_err
    assert "no selectable text" not in short_err.lower()

    # Truly blank / image-only presentation (only synthetic ## Slide N headings)
    empty_prs = Presentation()
    empty_prs.slides.add_slide(empty_prs.slide_layouts[6])
    empty_path = tmp_path / "empty_slides.pptx"
    empty_prs.save(empty_path)

    empty_pages, _ = parse_pptx_pages(str(empty_path))
    assert _has_extracted_text(empty_pages, ".pptx") is False
    empty_err = _no_text_error_for_ext(".pptx", filtered_out=False)
    assert "no selectable text" in empty_err.lower()


@pytest.mark.unit
def test_no_text_error_for_ext_matches_file_type():
    assert _no_text_error_for_ext(".pdf") == NO_TEXT_ERROR
    assert "PDF" in _no_text_error_for_ext(".pdf")

    pptx_err = _no_text_error_for_ext(".pptx")
    assert "presentation" in pptx_err.lower() or "pptx" in pptx_err.lower()
    assert "PDF" not in pptx_err
    assert "OCR" not in pptx_err

    pptx_short_err = _no_text_error_for_ext(".pptx", filtered_out=True)
    assert "too little text" in pptx_short_err.lower()
    assert "no selectable text" not in pptx_short_err.lower()

    docx_err = _no_text_error_for_ext(".docx")
    assert "Word" in docx_err or "DOCX" in docx_err
    assert "PDF" not in docx_err

    txt_err = _no_text_error_for_ext(".txt")
    assert "PDF" not in txt_err