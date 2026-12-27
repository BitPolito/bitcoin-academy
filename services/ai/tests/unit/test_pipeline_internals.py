"""Ingestion pipeline internals — cleaning, block segmentation, chunking.

pipeline.py is the largest module in the backend and the one whose defects are
hardest to notice: bad chunking does not raise, it just quietly degrades every
answer that depends on the affected passage. These tests pin the behaviour that
retrieval quality rests on.

Parser entry points that require real PDF/PPTX/DOCX libraries are covered in
tests/integration/test_pipeline_e2e.py; this file covers the pure functions.
"""
import json
import time

import pytest

from app.workers import pipeline


# ---------------------------------------------------------------------------
# Word counting and boilerplate detection
# ---------------------------------------------------------------------------

def test_word_count_ignores_extra_whitespace():
    assert pipeline._word_count("  one   two \n three ") == 3


def test_word_count_of_empty_text_is_zero():
    assert pipeline._word_count("   \n  ") == 0


def _pages(*texts: str) -> list[dict]:
    return [{"page": i + 1, "text": t} for i, t in enumerate(texts)]


def test_boilerplate_detection_is_skipped_for_short_documents():
    """Fewer than five pages is too small a sample; guessing would strip real content."""
    pages = _pages("Chapter 1\nHeader", "Chapter 2\nHeader")
    assert pipeline.detect_boilerplate(pages) == set()


def test_repeated_running_header_is_detected():
    pages = _pages(*[f"The Bitcoin Standard\nContent for page {i}" for i in range(6)])
    boilerplate = pipeline.detect_boilerplate(pages)
    assert "The Bitcoin Standard" in boilerplate


_DEFINITION = "A hash function maps data of any size to a fixed size."


def test_a_definition_repeated_once_in_a_short_document_is_kept():
    pages = _pages(*[f"Slide {i}\n{_DEFINITION if i in (1, 4) else 'Other text'} \nEnd {i}" for i in range(5)])
    assert _DEFINITION not in pipeline.detect_boilerplate(pages)


def test_a_definition_in_the_body_of_many_pages_is_kept_but_the_footer_is_not():
    body = "\n".join(["Line {i}a", "Line {i}b", "Line {i}c", _DEFINITION, "Line {i}d", "Line {i}e"])
    pages = _pages(*[f"{body.format(i=i)}\nBitPolito Academy\n\nPage {i}" for i in range(6)])
    assert pipeline.detect_boilerplate(pages) == {"BitPolito Academy"}


def test_a_line_removed_from_the_edges_of_three_pages_stays_in_the_body_of_a_fourth():
    at_the_edge = f"{_DEFINITION}\nOne\nTwo\nThree\nFour\nFive\nSix"
    # The patterns remove the first line. The definition is still the fourth, not at the edge.
    in_the_body = f"8 | Chapter 1: Introduction\nOne\nTwo\n{_DEFINITION}\nThree\nFour\nFive"
    pages = _pages(at_the_edge, at_the_edge, at_the_edge, in_the_body, "Other text")

    boilerplate = pipeline.detect_boilerplate(pages)
    cleaned = [pipeline.clean_page(p["text"], boilerplate) for p in pages]

    assert [_DEFINITION in text for text in cleaned] == [False, False, False, True, False]


def test_unique_lines_are_not_treated_as_boilerplate():
    pages = _pages(*[f"Unique content line {i}" for i in range(6)])
    assert pipeline.detect_boilerplate(pages) == set()


def test_short_lines_are_ignored_by_boilerplate_detection():
    """Lines of three characters or fewer are too generic to strip safely."""
    pages = _pages(*["ab\nreal content here" for _ in range(6)])
    assert "ab" not in pipeline.detect_boilerplate(pages)


def test_line_repeated_on_one_page_counts_once():
    """A line repeated many times on a single page must not look document-wide."""
    pages = _pages("dup\ndup\ndup\ndup", *[f"page {i}" for i in range(5)])
    assert "dup" not in pipeline.detect_boilerplate(pages)


def test_clean_page_removes_detected_boilerplate():
    text = "The Bitcoin Standard\nActual lecture content."
    cleaned = pipeline.clean_page(text, {"The Bitcoin Standard"})
    assert "The Bitcoin Standard" not in cleaned
    assert "Actual lecture content." in cleaned


def test_clean_page_collapses_excess_blank_lines():
    cleaned = pipeline.clean_page("a\n\n\n\n\nb", set())
    assert "\n\n\n" not in cleaned


def test_clean_page_removes_a_running_header_after_blank_lines():
    assert pipeline.clean_page("a\n\n\n  8 | Chapter 1: Introduction\nb", set()) == "a\n\nb"


@pytest.mark.parametrize("text", [
    pytest.param("a" + "\n" * 100_000 + "b", id="blank lines"),
    pytest.param("www." * 25_000, id="addresses"),
])
def test_clean_page_takes_a_time_proportional_to_the_text(text):
    start = time.perf_counter()
    pipeline.clean_page(text, set())
    assert time.perf_counter() - start < 3


def test_clean_page_without_boilerplate_preserves_content():
    text = "Bitcoin uses proof of work."
    assert pipeline.clean_page(text, set()) == text


# ---------------------------------------------------------------------------
# Spurious heading detection — PDF running headers rendered as markdown headings
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "heading",
    [
        "## 32",
        "# 44",
        "## 34 T H E B I T C O I N S T A N D A R D",
        "## P R O L O G U E",
        "## B I B L I O G R A P H Y",
        "## viii C O N T E N T S",
        "## ~~k~~",
        "## xiv",
        "## xviii",
    ],
)
def test_running_header_artifacts_are_spurious(heading: str):
    """These come from LaTeX running headers, not from real document structure.
    Treating them as sections would fragment chunks at meaningless boundaries."""
    assert pipeline._is_spurious_heading(heading) is True


@pytest.mark.parametrize(
    "heading",
    [
        "## Introduction",
        "# Proof of Work",
        "### The UTXO Model",
        "## Chapter 3: Consensus",
        "## Bitcoin",
    ],
)
def test_genuine_headings_are_kept(heading: str):
    assert pipeline._is_spurious_heading(heading) is False


# ---------------------------------------------------------------------------
# Block segmentation
# ---------------------------------------------------------------------------

def _types(blocks: list[dict]) -> list[str]:
    return [b["type"] for b in blocks]


def test_headings_are_segmented_as_heading_blocks():
    blocks = pipeline._split_into_blocks("## Consensus\n\nSome paragraph text here.")
    assert "heading" in _types(blocks)


def test_paragraph_text_is_segmented_as_paragraph():
    blocks = pipeline._split_into_blocks("Bitcoin uses proof of work to order transactions.")
    assert "paragraph" in _types(blocks)


def test_latex_formula_is_extracted_as_an_atomic_block():
    """Formulas must survive chunking intact — splitting one destroys its meaning."""
    text = "Given the difficulty:\n\n$$H(x) < T$$\n\nthe miner wins."
    blocks = pipeline._split_into_blocks(text)
    assert "formula" in _types(blocks), f"Expected a formula block, got {_types(blocks)}"
    formula = next(b for b in blocks if b["type"] == "formula")
    assert "H(x) < T" in formula["text"]


def test_code_fence_is_extracted_as_an_atomic_block():
    text = "Example:\n\n```python\nprint('hello')\n```\n\nDone."
    blocks = pipeline._split_into_blocks(text)
    assert "code" in _types(blocks), f"Expected a code block, got {_types(blocks)}"


def test_markdown_table_is_segmented_as_a_table_block():
    text = "| Field | Size |\n|---|---|\n| version | 4 |\n| nonce | 4 |"
    blocks = pipeline._split_into_blocks(text)
    assert "table" in _types(blocks)


def test_empty_text_produces_no_blocks():
    assert pipeline._split_into_blocks("") == []


def test_whitespace_only_text_produces_no_blocks():
    assert pipeline._split_into_blocks("   \n\n  \t ") == []


# ---------------------------------------------------------------------------
# Paragraph splitting
# ---------------------------------------------------------------------------

def test_short_paragraph_is_not_split():
    text = "One short sentence."
    assert pipeline._split_paragraph(text, max_words=100) == [text]


def test_long_paragraph_is_split_into_multiple_pieces():
    text = ". ".join(f"Sentence number {i} with some filler words" for i in range(60)) + "."
    pieces = pipeline._split_paragraph(text, max_words=50)
    assert len(pieces) > 1


def test_split_pieces_respect_the_word_cap():
    text = ". ".join(f"Sentence number {i} with filler" for i in range(80)) + "."
    pieces = pipeline._split_paragraph(text, max_words=40)
    # Allow modest overshoot: a single sentence longer than the cap is not split.
    for piece in pieces:
        assert pipeline._word_count(piece) <= 40 * 2


def test_split_preserves_all_content():
    """Splitting must not silently drop text — lost content is lost retrieval."""
    sentences = [f"Fact number {i} about bitcoin" for i in range(30)]
    text = ". ".join(sentences) + "."
    pieces = pipeline._split_paragraph(text, max_words=25)
    joined = " ".join(pieces)
    for i in (0, 15, 29):
        assert f"Fact number {i}" in joined


def test_overlap_repeats_words_between_consecutive_pieces():
    """Overlap prevents a concept from being cut in half at a chunk boundary."""
    text = ". ".join(f"Sentence {i} carries meaning" for i in range(40)) + "."
    with_overlap = pipeline._split_paragraph(text, max_words=30, overlap_words=10)
    without_overlap = pipeline._split_paragraph(text, max_words=30, overlap_words=0)
    assert sum(pipeline._word_count(p) for p in with_overlap) >= sum(
        pipeline._word_count(p) for p in without_overlap
    )


def test_empty_paragraph_splits_to_nothing_usable():
    assert pipeline._split_paragraph("", max_words=50) in ([], [""])


# ---------------------------------------------------------------------------
# Chunk construction and metadata
# ---------------------------------------------------------------------------

def test_parent_chunk_carries_required_metadata():
    parent = pipeline._make_parent("doc1", 0, page=3, text="parent text", section="Consensus")
    assert parent["citation_page"] == 3
    assert parent["citation_section"] == "Consensus"
    assert parent["text"] == "parent text"
    assert parent["doc_id"] == "doc1"
    assert "doc1" in parent["id"]


def test_child_id_is_derivable_back_to_its_parent():
    """parent_expansion derives the parent id by stripping the _cNNNN suffix.
    If this naming changes, parent expansion silently stops working."""
    parent = pipeline._make_parent("doc1", 1, page=2, text="parent", section="S")
    child = pipeline._make_child(parent["id"], "doc1", 2, 0, "child text", "S")

    assert child["id"].startswith(parent["id"]), (
        f"Child id {child['id']!r} does not extend parent id {parent['id']!r}; "
        f"parent_expansion._parent_id_from_child would fail."
    )

    from app.services.parent_expansion import _parent_id_from_child
    assert _parent_id_from_child(child["id"]) == parent["id"]


def test_child_inherits_page_and_section_from_parent():
    parent = pipeline._make_parent("doc1", 0, page=7, text="parent", section="Mining")
    child = pipeline._make_child(parent["id"], "doc1", 7, 0, "child text", "Mining")
    assert child["citation_page"] == 7
    assert child["citation_section"] == "Mining"
    assert child["parent_id"] == parent["id"]


def test_child_records_its_chunk_type():
    parent = pipeline._make_parent("doc1", 0, page=1, text="p", section="S")
    child = pipeline._make_child(
        parent["id"], "doc1", 1, 0, "$$E=mc^2$$", "S", chunk_type="formula"
    )
    assert child["chunk_type"] == "formula"


# ---------------------------------------------------------------------------
# Chunk filtering
# ---------------------------------------------------------------------------

def _chunk(text: str, chunk_type: str = "paragraph") -> dict:
    return {
        "id": "c1",
        "text": text,
        "chunk_type": chunk_type,
        "citation_page": 1,
        "citation_section": "",
        "doc_id": "doc1",
    }


def test_short_text_is_kept_and_text_without_content_is_discarded():
    kept = pipeline.filter_chunks([_chunk("A short definition."), _chunk("---"), _chunk("12")])
    assert [c["text"] for c in kept] == ["A short definition."]


def test_substantial_paragraphs_are_kept():
    text = " ".join(f"word{i}" for i in range(40))
    assert len(pipeline.filter_chunks([_chunk(text)])) == 1


def test_short_tables_are_kept_despite_the_paragraph_threshold():
    """A single table row is meaningful even though it is only a few words."""
    kept = pipeline.filter_chunks([_chunk("| version | 4 |", chunk_type="table")])
    assert len(kept) == 1, "Table rows must not be filtered by the paragraph threshold"


def test_empty_chunk_list_filters_to_empty():
    assert pipeline.filter_chunks([]) == []


# ---------------------------------------------------------------------------
# Parent/child chunking end to end
# ---------------------------------------------------------------------------

def test_build_parent_child_chunks_returns_both_levels():
    pages = [{"page": 1, "text": " ".join(f"word{i}" for i in range(300))}]
    parents, children, _sections = pipeline.build_parent_child_chunks(pages, "doc1")

    assert parents, "Expected at least one parent chunk"
    assert children, "Expected at least one child chunk"


def test_every_child_maps_to_an_existing_parent():
    """An orphaned child cannot be expanded, so its generation context degrades."""
    pages = [{"page": 1, "text": " ".join(f"word{i}" for i in range(600))}]
    parents, children, _sections = pipeline.build_parent_child_chunks(pages, "doc1")

    parent_ids = {p["id"] for p in parents}
    from app.services.parent_expansion import _parent_id_from_child

    for child in children:
        derived = _parent_id_from_child(child["id"])
        assert derived in parent_ids, (
            f"Child {child['id']} derives parent {derived!r}, which is not among "
            f"the emitted parents."
        )


def test_children_are_smaller_than_parents():
    """Children are the retrieval unit, parents the context unit."""
    pages = [{"page": 1, "text": " ".join(f"word{i}" for i in range(900))}]
    parents, children, _sections = pipeline.build_parent_child_chunks(pages, "doc1")

    avg_parent = sum(pipeline._word_count(p["text"]) for p in parents) / len(parents)
    avg_child = sum(pipeline._word_count(c["text"]) for c in children) / len(children)
    assert avg_child < avg_parent


def test_child_chunks_respect_the_embedding_word_cap():
    """Children longer than the cap get truncated by the embedding model, which
    silently discards the tail of the passage."""
    pages = [{"page": 1, "text": " ".join(f"word{i}" for i in range(2000))}]
    _, children, _sections = pipeline.build_parent_child_chunks(pages, "doc1")

    for child in children:
        assert pipeline._word_count(child["text"]) <= pipeline._CHILD_MAX_WORDS, (
            f"Child chunk of {pipeline._word_count(child['text'])} words exceeds "
            f"the {pipeline._CHILD_MAX_WORDS}-word cap and would be truncated at "
            f"embedding time."
        )


def test_empty_pages_produce_no_chunks():
    parents, children, sections = pipeline.build_parent_child_chunks([], "doc1")
    assert parents == []
    assert children == []
    assert sections == []


def test_page_numbers_are_preserved_through_chunking():
    """Citations point at pages; losing the page number breaks source grounding."""
    pages = [
        {"page": 5, "text": " ".join(f"alpha{i}" for i in range(200))},
        {"page": 6, "text": " ".join(f"beta{i}" for i in range(200))},
    ]
    _, children, _sections = pipeline.build_parent_child_chunks(pages, "doc1")
    pages_seen = {c["citation_page"] for c in children}
    assert pages_seen <= {5, 6}
    assert pages_seen, "No page metadata survived chunking"


# ---------------------------------------------------------------------------
# Short texts (#454)
# ---------------------------------------------------------------------------

_LONG = " ".join(f"Sentence {i} explains how nodes check blocks." for i in range(8))  # 56 words
_CODE = "```\nbitcoin-cli getblockcount\n```"


def _build(*pages: str) -> tuple[list[dict], list[dict]]:
    parents, children, _ = pipeline.build_parent_child_chunks(_pages(*pages), "doc1")
    return parents, pipeline.filter_chunks(children)


def _flat(text: str) -> str:
    return " ".join(text.split())


def _assert_children_hold_every_word(parents: list[dict], children: list[dict]) -> None:
    for parent in parents:
        texts = [_flat(c["text"]) for c in children if c["parent_id"] == parent["id"]]
        assert all(text in _flat(parent["text"]) for text in texts)
        assert set(" ".join(texts).split()) == set(parent["text"].split())


def test_section_with_only_a_short_text_is_a_passage_of_its_own_with_its_heading():
    page = f"## Nonce\n\nA number used once.\n\n## Blocks\n\n{_LONG}"
    parents, children = _build(page)

    for chunks in (parents, children):
        assert [(c["text"], c["citation_section"]) for c in chunks] == [
            ("## Nonce\n\nA number used once.", "Nonce"),
            (f"## Blocks\n\n{_LONG}", "Blocks"),
        ]


@pytest.mark.parametrize("short", [
    pytest.param(_CODE, id="code"),
    pytest.param("$$H(x) < T$$", id="formula"),
])
@pytest.mark.parametrize("order", [
    pytest.param(lambda short: [_LONG, short], id="after"),
    pytest.param(lambda short: [short, _LONG], id="before"),
])
def test_short_block_joins_its_neighbour_and_is_indexed_as_a_paragraph(order, short):
    """QVAC indexes paragraphs and tables by meaning, but no code and no formulas."""
    text = "\n\n".join(["## Height", *order(short)])

    parents, children = _build(text)

    assert [p["text"] for p in parents] == [text]
    assert [(c["text"], c["chunk_type"]) for c in children] == [(text, "paragraph")]


def test_run_of_short_blocks_is_one_passage_in_order():
    text = f"## Commands\n\nCount the blocks:\n\n{_CODE}\n\nThe target is:\n\n$$H(x) < T$$\n\nDone."

    parents, children = _build(text)

    assert [p["text"] for p in parents] == [text]
    assert [(c["text"], c["chunk_type"]) for c in children] == [(text, "paragraph")]


def test_short_sentence_next_to_a_table_makes_a_table():
    text = "## Fees\n\nFees by size.\n\n| Size | Fee |\n|---|---|\n| 250 | 10 |"

    _, children = _build(text)

    assert [(c["text"], c["chunk_type"]) for c in children] == [(text, "table")]


def test_short_text_never_joins_a_text_of_another_page_or_section():
    """A citation names one page, so the text has to be on it."""
    parents, children = _build(f"## Mining\n\n{_LONG}", "The miner wins.\n\n## Fees\n\nPaid to miners.")

    for chunks in (parents, children):
        assert [(c["text"], c["citation_page"], c["citation_section"]) for c in chunks] == [
            (f"## Mining\n\n{_LONG}", 1, "Mining"),
            ("The miner wins.", 2, "Mining"),
            ("## Fees\n\nPaid to miners.", 2, "Fees"),
        ]


def test_heading_at_the_end_of_a_page_stays_with_its_text():
    parents, _ = _build("## Nonce\n\n---", "A number used once.")

    assert [(p["text"], p["citation_page"]) for p in parents] == [
        ("## Nonce\n\nA number used once.", 2)
    ]


def test_short_end_of_a_long_paragraph_is_searchable_with_the_words_before_it():
    text = f"Miners {' '.join(f'word{i}' for i in range(147))}. The end is short."

    parents, children = _build(text)

    assert [p["text"] for p in parents] == [text]
    assert "word146. The end is short." in _flat(children[-1]["text"])
    assert all(25 <= pipeline._word_count(c["text"]) <= pipeline._CHILD_WORDS for c in children)
    _assert_children_hold_every_word(parents, children)


def test_short_code_after_a_long_paragraph_is_searchable_with_the_words_before_it():
    text = "\n\n".join([" ".join(f"Step {i} checks one more block of the chain." for i in range(60)), _CODE])

    parents, children = _build(text)

    assert [p["text"] for p in parents] == [text]
    assert (children[-1]["chunk_type"], children[-1]["text"].endswith(_CODE)) == ("paragraph", True)
    assert children[-1]["text"].startswith("Step ")
    assert all(25 <= pipeline._word_count(c["text"]) <= pipeline._CHILD_WORDS for c in children)
    _assert_children_hold_every_word(parents, children)


def test_short_end_of_a_long_parent_takes_the_sentences_before_it():
    sentences = [f"Fact {i} is about the blocks of the chain." for i in range(134)]  # 9 words each
    text = " ".join(sentences)

    parents, children = _build(text)

    assert " ".join(p["text"] for p in parents) == text
    assert len(parents) == 2
    assert all(25 <= pipeline._word_count(p["text"]) <= pipeline._PARENT_WORDS for p in parents)
    _assert_children_hold_every_word(parents, children)


def test_dense_short_texts_stay_within_the_embedding_context():
    code = "\n".join(f"{_HEX} {_HEX[::-1]}" for _ in range(20))
    parents, children = _build(f"Hashes:\n\n```\n{code}\n```\n\nThey are double hashes.")

    assert len(parents) == 1
    assert "Hashes:" in children[0]["text"] and "They are double hashes." in children[-1]["text"]
    assert all(
        pipeline._estimate_tokens(c["text"]) <= pipeline._CHILD_MAX_TOKENS for c in children
    )
    _assert_children_hold_every_word(parents, children)


@pytest.mark.parametrize("line", [
    "---", "***", "===", "12", "- 12 -", "Page 3 of 10", "Pagina 3 di 10", "pag. 3", "Slide 4", "3 / 10", "xiv",
    "xxviii", "2009", "•", "x", "---\n\n12", "```\n```", "|  |  |", "|---|---|",
])
def test_lines_without_content_are_left_out(line):
    assert _build(f"## Heading\n\n{line}", line) == ([], [])


@pytest.mark.parametrize("text", [
    "s = r / h", "f(x) = 3", "P(A) = 0.5", "y = -3", "x + y", "O(n)", "2^256", "21,000,000", "2009-01-03",
    "5%", "0.5", "\u94fe", "\u0648", "mix", "civil", "MIT", "Page layout",
])
def test_short_text_with_content_is_kept(text):
    parents, children = _build(f"## Heading\n\n{text}")
    assert [c["text"] for c in (*parents, *children)] == [f"## Heading\n\n{text}"] * 2


_CAPTION = "_Figure 1-2. A chain of blocks, each with the hash of the block before it_"


@pytest.mark.parametrize("short", ["| Size | Fee |\n| 250 | 10 |", _CODE, "$$H(x) < T$$"])
@pytest.mark.parametrize("order", [
    pytest.param(lambda short: [short, _CAPTION], id="caption-after"),
    pytest.param(lambda short: [_CAPTION, short], id="caption-before"),
    pytest.param(lambda short: [f"{_CAPTION} {_CAPTION} {_CAPTION}", short], id="long-caption-before"),
])
def test_figure_caption_does_not_take_a_short_neighbour_with_it(order, short):
    _, children = _build("\n\n".join(order(short)))
    assert [c["text"] for c in children] == [short]


def test_short_formula_before_a_long_text_that_starts_with_a_caption_is_searchable():
    words = " ".join(f"word{i}" for i in range(140))
    _, children = _build(f"$$H(x) < T$$\n\n{_CAPTION} {_CAPTION}.\n\nMiners {words}.")
    assert "$$H(x) < T$$" in children[0]["text"]


@pytest.mark.parametrize("heading", ["", "## Heading\n\n"])
def test_long_figure_caption_is_stored_but_not_searched(heading):
    text = f"{heading}{_CAPTION} {_CAPTION}"
    parents, children = _build(text)
    assert ([p["text"] for p in parents], children) == ([text], [])


def test_short_formula_after_a_caption_at_the_end_of_a_long_paragraph_is_searchable():
    words = " ".join(f"word{i}" for i in range(148))
    _, children = _build(f"Miners {words}. {_CAPTION} {_CAPTION}\n\n$$H(x) < T$$")
    assert "$$H(x) < T$$" in children[-1]["text"]


@pytest.mark.parametrize("body", [
    pytest.param("_ " * 380, id="dotted-line"),
    pytest.param("0 " * 700, id="bits"),
    pytest.param("The block is valid. " * 70, id="sentence"),
    pytest.param("hash hash hash " * 200, id="word"),
])
def test_short_formula_after_a_repetitive_text_is_searchable(body):
    parents, children = _build(f"## Ex\n\n{body}\n\n$$ H(x) < T $$")

    assert "$$ H(x) < T $$" in children[-1]["text"]
    _assert_children_hold_every_word(parents, children)


def test_joining_a_short_text_does_not_exceed_the_size_of_a_parent():
    text = " ".join(f"Fact {i} is about the blocks of the chain." for i in range(133))  # 1197 words
    parents, children = _build(f"{text}\n\n{_CODE}")

    assert [p["text"] for p in parents] == [text, _CODE]
    _assert_children_hold_every_word(parents, children)


def test_words_repeated_before_a_short_text_start_at_a_sentence():
    text = " ".join(f"Step {i} checks one more block of the long chain." for i in range(27))
    _, children = _build(f"{text}\n\n{_CODE}")

    assert children[-1]["text"] == (
        "Step 24 checks one more block of the long chain. "
        "Step 25 checks one more block of the long chain. "
        f"Step 26 checks one more block of the long chain.\n\n{_CODE}"
    )


def test_end_of_a_split_code_block_without_content_is_not_a_search_result():
    code = "\n".join(["    fee = fee + 1;"] * 56 + ["}" * 60])
    _, children = _build(f"```\n{code}\n```")
    assert len(children) == 1
    assert "}" not in children[0]["text"]


def test_long_text_after_a_heading_and_a_figure_caption_is_searchable():
    text = f"{'fee block ' * 50}merkle root {'fee block ' * 150}"  # one sentence, split by words
    parents, children = _build(f"## Key block.\n\n{_CAPTION}\n\n{text}")
    _assert_children_hold_every_word(parents, children)


def test_table_of_figures_with_small_numbers_is_searchable():
    text = "| _Figure 1. Hash rate_ | 12 |\n| _Figure 2. Fees_ | 40 |"
    _, children = _build(text)
    assert [c["text"] for c in children] == [text]


def test_short_text_under_a_figure_caption_is_searchable():
    text = f"{_CAPTION}\n\nFees rise."
    parents, children = _build(text)
    assert [c["text"] for c in (*parents, *children)] == [text, text]


def test_number_at_the_end_of_a_long_text_is_searchable():
    words = " ".join(f"word{i}" for i in range(149))
    _, children = _build(f"Miners {words}. The cap is reached. \"21\"")
    assert '"21"' in children[-1]["text"]


def test_slide_does_not_get_the_title_of_the_slide_before():
    pages = _pages("## Empty slide", "Miners earn the fees of a block.")
    [parent], [child], _ = pipeline.build_parent_child_chunks(pages, "deck", is_slides=True)
    assert parent["text"] == child["text"] == "Miners earn the fees of a block."


# ---------------------------------------------------------------------------
# JSONL export — the handoff to the QVAC indexer
# ---------------------------------------------------------------------------

def test_jsonl_export_writes_one_valid_object_per_line(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "QVAC_INGEST_DIR", tmp_path)

    chunks = [
        {"id": "c1", "text": "first chunk", "page": 1, "section": "S", "chunk_type": "paragraph"},
        {"id": "c2", "text": "second chunk", "page": 2, "section": "S", "chunk_type": "paragraph"},
    ]
    path = pipeline._write_jsonl(chunks, "doc-123")

    lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(lines) == 2
    for line in lines:
        json.loads(line)  # raises if the export is not valid JSONL


def test_jsonl_export_handles_an_empty_chunk_list(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "QVAC_INGEST_DIR", tmp_path)
    path = pipeline._write_jsonl([], "doc-empty")
    assert path.exists()
    assert [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()] == []


def test_module_aliases_are_registered_without_error():
    """Registering aliases twice must be safe — the worker imports it repeatedly."""
    pipeline._register_module_aliases()
    pipeline._register_module_aliases()

    import sys
    assert "services.ai.app.workers.pipeline" in sys.modules, (
        "The long-form alias was not registered — the ingester's sys.path "
        "setup silently stopped working."
    )
    assert sys.modules["services.ai.app.workers.pipeline"] is pipeline, (
        "The alias points at a different module object than the canonical "
        "app.workers.pipeline — re-registration created a duplicate instead "
        "of reusing the existing one."
    )


# ---------------------------------------------------------------------------
# Embedding context cap (#228)
# ---------------------------------------------------------------------------

_HEX = "0000000000002917ed80650c6174aac8dfc46f5fe36480aaef682ff6cd83c3ca"


def test_estimate_tokens_counts_hex_far_above_its_word_count():
    """A 64-char hash is one "word" but dozens of embedding tokens."""
    assert pipeline._estimate_tokens(_HEX) > 20
    assert pipeline._estimate_tokens("Bitcoin is peer to peer cash") <= 8


def test_hex_heavy_paragraph_children_fit_the_embedding_context():
    """Word-based caps let hex dumps through: QVAC rejected a 147-word chunk
    of ~770 tokens and the whole document lost its dense index."""
    text = " ".join(
        f"The block {i} has hash {_HEX} and the transaction {_HEX[::-1]} spends it."
        for i in range(40)
    )
    _parents, children, _sections = pipeline.build_parent_child_chunks(
        [{"page": 1, "text": text}], "doc1"
    )

    assert children
    assert all(
        pipeline._estimate_tokens(c["text"]) <= pipeline._CHILD_MAX_TOKENS for c in children
    )


def test_oversized_code_block_is_split_to_fit_the_embedding_context():
    """Tables, formulas and code blocks became a single child as large as their parent."""
    code = "\n".join(f'  "txid_{i}": "{_HEX}",' for i in range(60))
    text = "Intro paragraph about raw transactions.\n\n```\n{\n" + code + "\n}\n```\n"
    _parents, children, _sections = pipeline.build_parent_child_chunks(
        [{"page": 1, "text": text}], "doc1"
    )

    code_children = [c for c in children if c["chunk_type"] == "code"]
    assert len(code_children) > 1
    assert all(
        pipeline._estimate_tokens(c["text"]) <= pipeline._CHILD_MAX_TOKENS for c in children
    )
    assert len({c["id"] for c in children}) == len(children)


@pytest.mark.parametrize("word", [
    pytest.param("a" * 4_000_000, id="letters"),
    pytest.param("1" * 4_000_000, id="digits"),
    pytest.param("_" * 200_000, id="symbols"),
    pytest.param("_" * 100_000 + "a" * 100_000, id="symbols, then letters"),
    pytest.param("OP_1é" * 40_000, id="mixed"),
])
def test_a_long_word_is_split_within_the_limit_in_a_time_proportional_to_its_length(word):
    start = time.perf_counter()
    segments = pipeline._split_by_tokens(f"before {word} after")
    assert time.perf_counter() - start < 5

    assert "".join("".join(segments).split()) == f"before{word}after"
    assert max(map(pipeline._estimate_tokens, segments)) <= pipeline._CHILD_MAX_TOKENS
