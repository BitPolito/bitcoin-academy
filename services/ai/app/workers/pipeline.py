"""Document ingestion pipeline — QVAC-backed, structure-aware chunking.

Flow: parse (page-by-page) → clean → chunk (structure-aware) → filter → JSONL → QVAC /ingest
"""
import json
import logging
import os
import re
import zipfile
from collections import Counter
from pathlib import Path
from collections.abc import Iterable, Iterator
from threading import Lock
from typing import IO, Any
import httpx

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Path and env constants
# ---------------------------------------------------------------------------
_HERE = Path(__file__).resolve()
_SERVICES_AI = _HERE.parents[2]          # services/ai/

UPLOADS_DIR = Path(os.getenv("UPLOADS_DIR", str(_SERVICES_AI / "uploads")))
QVAC_INGEST_DIR = Path(os.getenv("QVAC_INGEST_DIR", str(_SERVICES_AI / "qvac_ingest")))
SUPPORTED_EXTENSIONS = (".pdf", ".pptx", ".docx", ".md", ".txt")
# Unpacked sizes. The parsers need up to 40 bytes of memory for each byte of XML,
# and the worker has 1 GB. A 500-page book has less than 2 MB of XML.
MAX_OFFICE_XML_BYTES = 10 * 1024 * 1024
# Images are compressed already, so a file at the upload limit of 50 MB stays below this.
MAX_OFFICE_BYTES = 100 * 1024 * 1024
_DOCX_MAX_COLUMNS = 63  # of a table in Word
NO_TEXT_ERROR = (
    "No searchable text was extracted from this document. Image-only or scanned PDFs "
    "are not supported (no OCR). Upload a PDF with selectable text."
)
_NO_TEXT_ERROR_BY_EXT = {
    ".pdf": NO_TEXT_ERROR,
    ".pptx": (
        "No selectable text was extracted from this presentation. Slides containing "
        "only images or flattened graphics are not supported. Upload a PPTX with selectable text."
    ),
    ".docx": (
        "No selectable text was extracted from this Word document. "
        "Upload a DOCX containing selectable text."
    ),
}
_DEFAULT_NO_TEXT_ERROR = (
    "No searchable text was extracted from this document. "
    "Upload a file with selectable text."
)
_INSUFFICIENT_TEXT_ERROR_BY_EXT = {
    ".pptx": (
        "Text was extracted from this presentation, but each slide had too little text "
        "to index (minimum {min_words} words besides the title). Add more text or speaker notes."
    ),
    ".pdf": (
        "Text was extracted from this PDF, but it is only page numbers, symbols or figure "
        "captions. Image-only or scanned PDFs are not supported (no OCR). Upload a PDF with "
        "selectable text."
    ),
    ".docx": (
        "Text was extracted from this Word document, but it is only numbers, symbols or figure "
        "captions. Upload a DOCX containing sentences."
    ),
}
_DEFAULT_INSUFFICIENT_TEXT_ERROR = (
    "Text was extracted from this document, but it is only numbers, symbols or figure "
    "captions. Upload a file containing sentences."
)


UNREADABLE_FILE_ERROR = (
    "This file could not be read. It may be damaged, incomplete or protected by a password. "
    "Open it on your computer, remove any password, save it again and upload the new copy."
)
OFFICE_FILE_TOO_LARGE_ERROR = (
    f"This file has too much content: more than {MAX_OFFICE_XML_BYTES >> 20} MB of text, "
    f"formatting and SVG images, or {MAX_OFFICE_BYTES >> 20} MB in total, once unpacked. "
    "Split it into smaller files and upload them one by one."
)
KEYWORD_INDEX_DAMAGED_ERROR = (
    "The keyword index of this course is damaged, so this document could not be added. "
    "Contact an administrator."
)
PROCESSING_FAILED_ERROR = (
    "Something went wrong on our side while processing this document. "
    "Retry it, and contact an administrator if it fails again."
)


def _no_text_error_for_ext(ext: str, *, filtered_out: bool = False) -> str:
    key = ext.lower()
    if filtered_out:
        template = _INSUFFICIENT_TEXT_ERROR_BY_EXT.get(key, _DEFAULT_INSUFFICIENT_TEXT_ERROR)
        return template.format(min_words=_MIN_WORDS_SLIDE)
    return _NO_TEXT_ERROR_BY_EXT.get(key, _DEFAULT_NO_TEXT_ERROR)

_SYNTHETIC_SLIDE_HEADING_RE = re.compile(r"^##\s+Slide\s+\d+$")

def _has_extracted_text(pages: list[dict], ext: str) -> bool:
    """Return True if parsed pages contain extracted text beyond fallback slide headings."""
    is_pptx = ext.lower() == ".pptx"
    for page_data in pages:
        text = str(page_data.get("text", "")).strip()
        if not text:
            continue
        for block in _split_into_blocks(text):
            btext = str(block.get("text", "")).strip()
            if not btext:
                continue
            if is_pptx and block.get("type") == "heading" and _SYNTHETIC_SLIDE_HEADING_RE.match(btext):
                continue
            return True
    return False

from app.db.models import ChunkParent, CourseDocument, DocumentProcessingStage, DocumentStatus  # noqa: E402
from app.db.session import get_db_context                                           # noqa: E402
from app.repositories import document_repo                                          # noqa: E402
from app.services import cache_service, qvac_router                                 # noqa: E402

# ---------------------------------------------------------------------------
# sys.modules aliasing — dual-import guard
# ---------------------------------------------------------------------------
# Register 'services.ai.app.*' as aliases for 'app.*' in sys.modules.
# This ensures that classes imported via either path are the same objects,
# preventing silent Pydantic isinstance failures when the worker is invoked
# from the project root instead of from services/ai/.
import sys as _sys
import types as _types


def _register_module_aliases() -> None:
    canonical = "app"
    alias_root = "services.ai.app"

    for ns_name in ("services", "services.ai", "services.ai.app"):
        if ns_name not in _sys.modules:
            ns = _types.ModuleType(ns_name)
            ns.__path__ = []
            _sys.modules[ns_name] = ns

    for name in list(_sys.modules):
        if name == canonical or name.startswith(canonical + "."):
            long_name = alias_root + name[len(canonical):]
            _sys.modules.setdefault(long_name, _sys.modules[name])


_register_module_aliases()

# ---------------------------------------------------------------------------
# Chunking parameters
# ---------------------------------------------------------------------------
_PARENT_WORDS = 1200    # parent chunk: LLM context window (≈ 1500 tokens)
_CHILD_WORDS = 150      # child chunk: retrieval unit (≈ 200 tokens)
_CHILD_MAX_WORDS = 350  # hard cap: single long sentence can exceed 150-word target; 350 ≈ 455 tokens (GTE-Large limit 512)
# Word caps do not bound tokens: hex, CLI output and JSON tokenize far denser
# than prose, and QVAC rejects the whole ingest batch when one chunk exceeds the
# embedding model's 512-token context (#228). Every child is capped by an
# estimated token count, with a margin for the estimate's error.
_CHILD_MAX_TOKENS = 400
_CHILD_OVERLAP = 30     # overlap between consecutive child chunks (words)
_MAX_WORDS = 400        # legacy: only used by chunk_pages() (no longer called by run())
_OVERLAP_WORDS = 50     # legacy: overlap used by chunk_pages()
_MIN_WORDS = 25         # shorter texts are joined to a neighbour of their section
_MIN_WORDS_TABLE = 4    # table threshold: one data row is enough (cells are short)
_MIN_WORDS_SLIDE = 3    # slide threshold, title excluded: slides are short but written on purpose

_RAG_CONTEXTUAL_CHUNKS = os.getenv("RAG_CONTEXTUAL_CHUNKS", "false").lower() == "true"
_CONTEXTUAL_TIMEOUT = float(os.getenv("QVAC_CONTEXTUAL_TIMEOUT", "25"))

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _word_count(text: str) -> int:
    return len(text.split())


_TOKEN_PIECE_RE = re.compile(r"[A-Za-z]+|\d+|[^\sA-Za-z\d]")


def _chars_per_token(piece: str) -> int:
    if piece[0].isalpha():
        return 6
    return 2 if piece[0].isdigit() else 1


def _estimate_tokens(text: str) -> int:
    """Conservative WordPiece-style token estimate for the embedding model.

    Letter runs cost about one token per 6 characters, digit runs one per
    2 characters (hashes and amounts split into short pieces), and every
    symbol is a token of its own (JSON, hex prefixes, CLI flags).
    """
    return sum(
        -(-len(piece) // _chars_per_token(piece)) for piece in _TOKEN_PIECE_RE.findall(text)
    )


def _cut_word(word: str, max_tokens: int) -> Iterator[str]:
    """Cut a word into parts of at most max_tokens, reading it once."""
    start, budget = 0, max_tokens
    for match in _TOKEN_PIECE_RE.finditer(word):
        per_token = _chars_per_token(match.group())
        position = match.start()
        while match.end() - position > budget * per_token:
            position += budget * per_token
            yield word[start:position]
            start, budget = position, max_tokens
        budget -= -(-(match.end() - position) // per_token)
    yield word[start:]


def _split_by_tokens(text: str, max_tokens: int = _CHILD_MAX_TOKENS) -> list[str]:
    """Split text into segments under max_tokens, keeping whole lines when
    possible (code, JSON), then whole words, then raw characters."""
    if _estimate_tokens(text) <= max_tokens:
        return [text]

    units: list[str] = []
    for line in text.splitlines():
        if _estimate_tokens(line) <= max_tokens:
            units.append(line)
            continue
        for word in line.split():
            units.extend(_cut_word(word, max_tokens))

    segments: list[str] = []
    current: list[str] = []
    budget = 0
    for unit in units:
        cost = _estimate_tokens(unit) + 1
        if current and budget + cost > max_tokens:
            segments.append("\n".join(current).strip())
            current, budget = [], 0
        current.append(unit)
        budget += cost
    if current:
        segments.append("\n".join(current).strip())
    return [seg for seg in segments if seg]


_FIGURE_CAPTION_RE = re.compile(r'_Figure\s+\d[^_]*_', re.IGNORECASE)

# Patterns da rimuovere da ogni pagina
_STRIP_PATTERNS = [
    re.compile(r'www\.\S{1,253}\.ir\b[^\S\n]*', re.IGNORECASE),       # watermark EBooksWorld e simili
    re.compile(r'www\.\S{1,253}\.com/?\s*\n', re.IGNORECASE),          # altri watermark URL inline
    re.compile(r'^[^\S\n]*\d+\s*\|\s*Chapter[^\n]*', re.MULTILINE),   # "8 | Chapter 1: Introduction"
    re.compile(r'[­​‌‍﻿]'),                                         # unicode invisibili (soft-hyphen, ZWS, ecc.)
    # PDF running-header artifacts produced by pymupdf4llm for LaTeX books:
    # "## 32"  — even-page running header (just a page number formatted as heading)
    # "## 34 T H E B I T C O I N S T A N D A R D" — odd-page: page# + spaced book title
    re.compile(r'^#{1,4}\s+\d+(?:\s+(?:[A-Z]\s+)+[A-Z]+)?\s*$', re.MULTILINE),
    # Standalone book page numbers in paragraph text (e.g. "219" alone on a line)
    re.compile(r'^\d{1,4}\s*$', re.MULTILINE),
    # LaTeX source metadata lines injected by pymupdf4llm (typesetting artefacts):
    # "Ammous c01.tex V1 - 03/05/2018 1:08pm Page 10"
    re.compile(r'^[A-Za-z]+\s+\w+\.tex\s+V\d+[^\n]*$', re.MULTILINE),
]

# Regex per sentence splitting (fine frase + inizio maiuscola)
_SENTENCE_SPLIT_RE = re.compile(r'(?<=[.!?])\s+(?=[A-Z\"])')


# ---------------------------------------------------------------------------
# Stage 0 — Docling PDF parser (optional, activated by USE_DOCLING=true)
# ---------------------------------------------------------------------------

def _parse_pdf_with_docling(file_path: str) -> tuple[list[dict], int]:
    """Docling-based PDF parser — returns the same pages format as parse_pdf_pages.

    Docling produces higher-quality structured extraction (better table handling,
    heading detection, formula recognition) than pymupdf4llm. Activated when
    USE_DOCLING=true; otherwise parse_pdf_pages (pymupdf4llm) is used.

    Falls back to parse_pdf_pages if Docling is not installed or conversion fails.
    """
    from collections import defaultdict
    from docling.document_converter import DocumentConverter

    converter = DocumentConverter()
    result = converter.convert(file_path)
    doc = result.document

    page_texts: dict[int, list[str]] = defaultdict(list)

    for item, _ in doc.iterate_items():
        prov_list = getattr(item, "prov", None)
        prov = prov_list[0] if prov_list else None
        page_no = int(prov.page_no) if prov else 0

        # Tables: export to markdown for structured representation
        raw_text: str = ""
        try:
            from docling_core.types.doc.document import TableItem
            if isinstance(item, TableItem):
                try:
                    raw_text = item.export_to_dataframe().to_markdown(index=False) or ""
                except Exception:
                    raw_text = getattr(item, "text", None) or ""
            else:
                raw_text = getattr(item, "text", None) or ""
        except ImportError:
            raw_text = getattr(item, "text", None) or ""

        text = raw_text.strip()
        if not text:
            continue
        # Fix PDF ligature corruption (same as StructuralParser._sanitize_text)
        text = text.replace("昀椀", "fi").replace("昀氀", "fl")
        page_texts[page_no].append(text)

    pages = [
        {"page": pno, "text": "\n\n".join(blocks)}
        for pno, blocks in sorted(page_texts.items())
        if any(b.strip() for b in blocks)
    ]
    page_count = len(getattr(doc, "pages", pages))
    return pages, page_count


_USE_DOCLING = os.getenv("USE_DOCLING", "false").lower() == "true"


# ---------------------------------------------------------------------------
# Stage 1 — Parsers (page-by-page)
# ---------------------------------------------------------------------------

def parse_pdf_pages(file_path: str) -> tuple[list[dict], int]:
    """pymupdf4llm page_chunks=True → [{page, text}] + page count.

    Ogni elemento corrisponde a una pagina PDF con il suo numero (1-indexed).
    """
    import pymupdf4llm
    import fitz

    raw = pymupdf4llm.to_markdown(file_path, page_chunks=True)
    pages = []
    for p in raw:
        meta = p.get("metadata", {}) if isinstance(p, dict) else {}
        # get_metadata in pymupdf4llm sets page = pno + 1 (already 1-indexed)
        # pymupdf4llm ≥1.27 uses "page_number" (1-indexed); older builds used "page"
        page_num = meta.get("page_number") or meta.get("page") or 0
        text = p.get("text", "") if isinstance(p, dict) else str(p)
        pages.append({"page": page_num, "text": text})

    with fitz.open(file_path) as pdf:
        page_count = pdf.page_count

    return pages, page_count


def office_file_fits(source: str | IO[bytes]) -> bool:
    """Whether the unpacked content of a DOCX or PPTX file is within the size limits.

    Raises BadZipFile, RuntimeError, EOFError, ValueError or zlib.error on a damaged file.
    """
    total = xml = 0
    with zipfile.ZipFile(source) as archive:
        for info in archive.infolist():
            # Office files use no other method, and reads of the others are not bounded.
            if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise zipfile.BadZipFile(f"Unexpected compression method in {info.filename}")
            # zipfile stops at the declared size, which may be false: read up to the limit.
            info.file_size = MAX_OFFICE_BYTES + 1
            is_xml = None
            with archive.open(info) as part:
                while block := part.read(1024 * 1024):
                    if is_xml is None:
                        # By content: the type of a part does not depend on its name.
                        start = block.lstrip(b" \t\r\n\0\xef\xbb\xbf\xff\xfe")
                        is_xml = not start or start.startswith(b"<")
                    total += len(block)
                    xml += len(block) if is_xml else 0
                    if total > MAX_OFFICE_BYTES or xml > MAX_OFFICE_XML_BYTES:
                        return False
    return True


def _table_rows(rows: Iterable[Iterable[str]]) -> list[str]:
    """Markdown rows of a table, keeping empty cells aligned."""
    texts = ([" ".join(cell.split()) for cell in row] for row in rows)
    return ["| " + " | ".join(cells) + " |" for cells in texts if any(cells)]


def _extract_pptx_shape_text(
    shapes: Iterable[Any], skip_shape_id: int | None = None
) -> list[str]:
    """Recursively extract selectable text from text boxes, placeholders, tables, and groups.

    Date, footer and slide number placeholders repeat on every slide and are skipped.
    """
    from pptx.enum.shapes import PP_PLACEHOLDER

    parts: list[str] = []
    for shape in shapes:
        if skip_shape_id is not None and shape.shape_id == skip_shape_id:
            continue
        if shape.is_placeholder and shape.placeholder_format.type in (
            PP_PLACEHOLDER.DATE, PP_PLACEHOLDER.FOOTER, PP_PLACEHOLDER.SLIDE_NUMBER
        ):
            continue
        if shape.has_text_frame:
            text = shape.text_frame.text.strip()
            if text:
                parts.append(text)
        elif shape.has_table:
            parts.extend(_table_rows([cell.text for cell in row.cells] for row in shape.table.rows))
        elif hasattr(shape, "shapes"):
            parts.extend(_extract_pptx_shape_text(shape.shapes, skip_shape_id=skip_shape_id))
    return parts


def parse_pptx_pages(file_path: str) -> tuple[list[dict], int]:
    """python-pptx -> [{page=slide_num, text}] for each slide."""
    from pptx import Presentation

    prs = Presentation(file_path)
    slides = []
    for i, slide in enumerate(prs.slides, 1):
        title_shape = slide.shapes.title
        title_text = (
            title_shape.text.strip()
            if title_shape and title_shape.has_text_frame
            else ""
        )
        title = title_text or f"Slide {i}"
        skip_id = title_shape.shape_id if title_text else None

        body_parts = _extract_pptx_shape_text(slide.shapes, skip_shape_id=skip_id)
        body = "\n".join(body_parts)

        notes = ""
        if slide.has_notes_slide:
            nf = slide.notes_slide.notes_text_frame
            notes = nf.text.strip() if nf else ""

        parts = [f"## {title}"]
        if body:
            parts.append(body)
        if notes:
            parts.append(f"*Notes: {notes}*")
        slides.append({"page": i, "text": "\n\n".join(parts)})

    return slides, len(prs.slides)


def _docx_cell_texts(cell: Any) -> Iterator[str]:
    """Texts of the paragraphs of a cell, and of the tables inside it."""
    from docx.text.paragraph import Paragraph

    for item in cell.iter_inner_content():
        if isinstance(item, Paragraph):
            yield item.text
        else:
            for row in item.rows:
                yield from _docx_row_texts(row)


def _docx_row_texts(row: Any) -> Iterator[str]:
    """Return one text per column. A merged cell has its text in the first one only.

    `row.cells` would repeat the text in every row and column that the cell covers.
    """
    from docx.table import _Cell

    for tc in row._tr.tc_lst:
        is_covered = tc.vMerge == "continue"
        yield "" if is_covered else " ".join(_docx_cell_texts(_Cell(tc, row.table)))
        yield from [""] * (min(tc.grid_span, _DOCX_MAX_COLUMNS) - 1)


def parse_docx_pages(file_path: str) -> tuple[list[dict], int]:
    """python-docx → singola entry [{page=1, text}] (nessun page count affidabile)."""
    from docx import Document
    from docx.enum.style import WD_STYLE_TYPE
    from docx.table import Table

    doc = Document(file_path)
    # Paragraph.style searches all the styles again for each paragraph.
    style_names = {s.style_id: s.name for s in doc.styles if s.type == WD_STYLE_TYPE.PARAGRAPH}
    default_style = doc.styles.default(WD_STYLE_TYPE.PARAGRAPH)
    default_name = default_style.name if default_style is not None else None
    lines = []
    for para in doc.iter_inner_content():
        if isinstance(para, Table):
            rows = _table_rows(map(_docx_row_texts, para.rows))
            if rows:
                lines.append("\n".join(rows))
            continue
        if not para.text.strip():
            continue
        style_name = style_names.get(para._p.style, default_name) or ""
        if style_name.startswith("Heading"):
            number = style_name.split()[-1]
            # Word has nine levels.
            level = int(number) if len(number) == 1 and number.isdecimal() else 2
            lines.append(f"{'#' * level} {para.text.strip()}")
        else:
            lines.append(para.text.strip())

    return [{"page": 1, "text": "\n\n".join(lines)}], 0


# ---------------------------------------------------------------------------
# Stage 2 — Cleaner
# ---------------------------------------------------------------------------

_EDGE_LINES = 3  # how far a running header or footer reaches into a page


def _edge_lines(lines: list[str]) -> set[int]:
    """Positions of the first and last lines of a page that hold text."""
    filled = [i for i, line in enumerate(lines) if line.strip()]
    return {*filled[:_EDGE_LINES], *filled[-_EDGE_LINES:]}


def detect_boilerplate(pages: list[dict], min_freq: float = 0.3) -> set[str]:
    """Return the running headers and footers: lines to remove from the edges of every page.

    They are the first or last lines of at least min_freq of the pages, and of three
    pages or more: a definition repeated in a lecture is course material (#416).
    A document with fewer than 5 pages is too small a sample.
    """
    if len(pages) < 5:
        return set()

    line_counts: Counter = Counter()
    for p in pages:
        lines = p["text"].splitlines()
        edges = {lines[i].strip() for i in _edge_lines(lines)}
        line_counts.update(line for line in edges if len(line) > 3)

    threshold = max(3, len(pages) * min_freq)
    return {line for line, count in line_counts.items() if count >= threshold}


def clean_page(text: str, boilerplate: set[str]) -> str:
    """Rimuove watermark, boilerplate ripetuti e unicode invisibili da una pagina."""
    # Only at the edges, where it was detected: the same line in the body is course material.
    # Before the patterns, which can remove a line and move the edge.
    if boilerplate:
        lines = text.splitlines()
        edges = _edge_lines(lines)
        text = "\n".join(
            line for i, line in enumerate(lines) if i not in edges or line.strip() not in boilerplate
        )

    # Rimuovi pattern fissi
    for pat in _STRIP_PATTERNS:
        text = pat.sub("", text)

    # Comprimi newline multipli
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


# ---------------------------------------------------------------------------
# Stage 3 — Structure-aware chunker
# ---------------------------------------------------------------------------

_LATEX_BLOCK_RE = re.compile(r'\$\$.+?\$\$', re.DOTALL)
_CODE_FENCE_RE = re.compile(r'```.*?```', re.DOTALL)

# Spurious headings emitted by pymupdf4llm from LaTeX running headers / artifacts:
#   - Pure page number:                 "32", "44"
#   - Page + spaced book title:         "34 T H E B I T C O I N S T A N D A R D"
#   - Pure spaced-caps (section name):  "P R O L O G U E", "B I B L I O G R A P H Y"
#   - Roman-numeral + spaced-caps:      "viii C O N T E N T S"
#   - Decorative strikethrough:         "~~k~~" (PDF ornament converted to markdown)
#   - Lowercase Roman numeral labels:   "xiv", "xviii" (front-matter page labels)
_SPURIOUS_HEADING_RE = re.compile(
    r'^\d+(?:\s+(?:[A-Z]\s+)+[A-Z]+)?\s*$'         # digit or digit + spaced-caps
    r'|'
    r'^(?:[a-z]+\s+)?(?:[A-Z]\s+){3,}[A-Z]+\s*$',  # pure/roman-prefix spaced-caps (≥4 caps)
)
_ROMAN_NUMERAL_RE = re.compile(r'^[ivxlcdm]+$')  # lowercase Roman numerals (front-matter labels)


def _is_spurious_heading(heading_text: str) -> bool:
    """Returns True for PDF running-header lines formatted as markdown headings."""
    bare = re.sub(r'^#{1,4}\s+', '', heading_text).strip()
    if _SPURIOUS_HEADING_RE.match(bare):
        return True
    # Strikethrough-only content — decorative PDF artifacts (e.g. "~~k~~")
    if not re.sub(r'~~[^~]*~~', '', bare).strip():
        return True
    # Standalone lowercase Roman numeral (front-matter page labels: xiv, xviii …)
    if _ROMAN_NUMERAL_RE.match(bare):
        return True
    return False


def _split_into_blocks(text: str) -> list[dict]:
    """Segmenta il testo in blocchi tipizzati: heading | table | formula | code | paragraph.

    Formula ($$...$$) e code fence (```...```) vengono estratti come blocchi atomici
    prima del parsing riga per riga, per preservarli intatti.
    """
    # Extract LaTeX block formulas and code fences as standalone blocks first,
    # replacing them with a sentinel so line-by-line parsing is not disrupted.
    sentinel_map: dict[str, dict] = {}

    def _replace(m: re.Match, block_type: str) -> str:
        key = f"\x00BLOCK{len(sentinel_map)}\x00"
        sentinel_map[key] = {"type": block_type, "text": m.group(0).strip()}
        return f"\n{key}\n"

    text = _LATEX_BLOCK_RE.sub(lambda m: _replace(m, "formula"), text)
    text = _CODE_FENCE_RE.sub(lambda m: _replace(m, "code"), text)

    blocks: list[dict] = []
    current_type: str = "paragraph"
    current_lines: list[str] = []

    def flush() -> None:
        if current_lines:
            t = "".join(current_lines).strip()
            if t:
                blocks.append({"type": current_type, "text": t})
            current_lines.clear()

    for line in text.splitlines(keepends=True):
        stripped = line.strip()

        if stripped in sentinel_map:
            flush()
            current_type = "paragraph"
            blocks.append(sentinel_map[stripped])
        elif re.match(r'^#{1,4}\s+\S', stripped):
            if _is_spurious_heading(stripped):
                continue  # discard page-number / running-header fake headings
            flush()
            blocks.append({"type": "heading", "text": stripped})
        elif stripped.startswith("|"):
            if current_type != "table":
                flush()
                current_type = "table"
            current_lines.append(line)
        else:
            if current_type == "table":
                if not stripped:
                    flush()
                    current_type = "paragraph"
                else:
                    flush()
                    current_type = "paragraph"
                    current_lines.append(line)
            else:
                current_type = "paragraph"
                current_lines.append(line)

    flush()
    return blocks


def _bare_length(text: str) -> int:
    """Characters without the white space, which splitting changes."""
    return sum(map(len, text.split()))


def _split_sentences(text: str, max_words: int, overlap_words: int = 0) -> list[tuple[int, str]]:
    """Divide un paragrafo lungo in sub-chunk ancorati a fine frase.

    overlap_words > 0 aggiunge una sliding window: ogni sub-chunk (tranne il primo)
    inizia con le ultime ~overlap_words parole del chunk precedente.

    Each piece comes with its position in text, counted without white space.
    """
    if _word_count(text) <= max_words:
        return [(0, text)]

    sentences = _SENTENCE_SPLIT_RE.split(text)
    result: list[tuple[int, list[str]]] = []
    current: list[str] = []
    current_words = 0
    end = 0

    for sent in sentences:
        sent_words = _word_count(sent)
        if current_words + sent_words > max_words and current:
            result.append((end - sum(map(_bare_length, current)), current))
            overlap: list[str] = []
            overlap_count = 0
            for s in reversed(current):
                w = _word_count(s)
                if overlap_count + w > overlap_words:
                    break
                overlap.insert(0, s)
                overlap_count += w
            current = overlap
            current_words = overlap_count
        current.append(sent)
        current_words += sent_words
        end += _bare_length(sent)

    if overlap_words == 0 and result:
        # A short end takes the last sentences of the piece before it.
        while current_words < _MIN_WORDS and len(result[-1][1]) > 1:
            current_words += _word_count(result[-1][1][-1])
            if current_words > max_words:
                break
            current.insert(0, result[-1][1].pop())
    result.append((end - sum(map(_bare_length, current)), current))

    return [(start, " ".join(piece)) for start, piece in result]


def _split_paragraph(text: str, max_words: int, overlap_words: int = 0) -> list[str]:
    return [piece for _, piece in _split_sentences(text, max_words, overlap_words)]


def _make_chunk(
    doc_id: str,
    page: int,
    idx: int,
    text: str,
    chunk_type: str,
    section: str,
) -> dict:
    return {
        "id": f"{doc_id}_{page:04d}_{idx:04d}",
        "text": text,
        "chunk_type": chunk_type,
        "citation_label": f"p. {page}",
        "citation_page": page,
        "citation_slide": 0,
        "citation_section": section,
        "doc_id": doc_id,
    }


def _make_parent(doc_id: str, parent_idx: int, page: int, text: str, section: str) -> dict:
    return {
        "id": f"{doc_id}_p{parent_idx:04d}",
        "text": text,
        "doc_id": doc_id,
        "citation_label": f"p. {page}",
        "citation_page": page,
        "citation_section": section,
    }


def _make_child(
    parent_id: str,
    doc_id: str,
    page: int,
    child_idx: int,
    text: str,
    section: str,
    chunk_type: str = "paragraph",
) -> dict:
    return {
        "id": f"{parent_id}_c{child_idx:04d}",
        "text": text,
        "chunk_type": chunk_type,
        "parent_id": parent_id,
        "citation_label": f"p. {page}",
        "citation_page": page,
        "citation_slide": 0,
        "citation_section": section,
        "doc_id": doc_id,
    }


def chunk_pages(pages: list[dict], doc_id: str) -> list[dict]:
    """Legacy flat-chunk function. Superseded by build_parent_child_chunks() in run().

    Mantenuta per compatibilità con eventuali chiamate esterne e test.
    """
    chunks: list[dict] = []
    current_section = ""
    chunk_idx = 0

    for page_data in pages:
        page_num = page_data["page"]
        text = page_data["text"]

        if not text.strip():
            continue

        blocks = _split_into_blocks(text)
        pending_heading = ""

        for block in blocks:
            btype = block["type"]
            btext = block["text"].strip()

            if not btext:
                continue

            if btype == "heading":
                heading_text = re.sub(r'^#{1,4}\s+', '', btext).strip()
                current_section = heading_text
                pending_heading = btext
                continue

            if btype == "table":
                full_text = f"{pending_heading}\n\n{btext}" if pending_heading else btext
                pending_heading = ""
                if _word_count(full_text) >= _MIN_WORDS_TABLE:
                    chunks.append(_make_chunk(doc_id, page_num, chunk_idx, full_text, "table", current_section))
                    chunk_idx += 1
                continue

            full_text = f"{pending_heading}\n\n{btext}" if pending_heading else btext
            pending_heading = ""

            for sub in _split_paragraph(full_text, _MAX_WORDS, overlap_words=_OVERLAP_WORDS):
                sub = sub.strip()
                if _word_count(sub) >= _MIN_WORDS:
                    chunks.append(_make_chunk(doc_id, page_num, chunk_idx, sub, "paragraph", current_section))
                    chunk_idx += 1

    return chunks


def _clean_section_title(title: str) -> str:
    """Strip markdown emphasis residue from heading titles (e.g. '**Prologue**')."""
    return re.sub(r'\*{1,3}|_{1,3}|`', '', title or '').strip()


_ATOMIC_TYPES = ("table", "formula", "code")
# A line with only a page number, such as "- 12 -", "Pagina 3 di 10" or "xiv", or with one letter.
_PAGE_NUMBER_RE = re.compile(
    r"[\s\-–—_*|.·•()\[\]~]*"
    r"(?:(?i:page|pagina|pag|pg|p|slide)\b[\s.:]*)?"
    r"(?:\d{1,4}|(?=[ivxl])(?:xl|l?x{0,3})(?:ix|iv|v?i{0,3})|[A-Za-z])"
    r"(?:\s*(?:/|(?i:of|di))\s*\d{1,4})?"
    r"[\s\-–—_*|.·•()\[\]~]*"
)
_FENCE_RE = re.compile(r"```\w*\n|```")
_BREAK_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z\"])|\n\s*\n|\n(?=\|)")  # sentence, block, table row


def _has_content(block_type: str, text: str) -> bool:
    """Whether a text is more than separators, symbols and page numbers."""
    if block_type in _ATOMIC_TYPES:
        return any(map(str.isalnum, _FENCE_RE.sub("", text)))
    return _word_count(text) >= _MIN_WORDS or any(
        any(map(str.isalnum, line)) and not _PAGE_NUMBER_RE.fullmatch(line)
        for line in text.splitlines()
    )


def _is_caption(block_type: str, text: str) -> bool:
    """Whether a paragraph has nothing besides figure captions and headings."""
    if block_type in _ATOMIC_TYPES:
        return False
    rest, captions = _FIGURE_CAPTION_RE.subn("", text)
    return captions > 0 and not _has_content("paragraph", re.sub(r"(?m)^#{1,6}\s.*\n", "", rest))


def _is_short(block_type: str, text: str, min_words: int) -> bool:
    return _word_count(text) < (_MIN_WORDS_TABLE if block_type == "table" else min_words)


def _join_blocks(blocks: list[tuple[str, str]]) -> tuple[str, str]:
    """One block with the text of all. QVAC indexes "paragraph" and "table" by meaning."""
    types = {block_type for block_type, _ in blocks}
    joined_type = types.pop() if len(types) == 1 else "table" if "table" in types else "paragraph"
    return joined_type, "\n\n".join(text for _, text in blocks)


def _group_short_blocks(
    blocks: list[tuple[str, str]], min_words: int
) -> list[list[tuple[str, str]]]:
    """Put each short block with the block before it, or with the next one when it is the first."""
    groups: list[list[tuple[str, str]]] = []
    for block in blocks:
        if groups and (
            _is_short(*block, min_words) or _is_short(*_join_blocks(groups[-1]), min_words)
        ) and _word_count(_join_blocks([*groups[-1], block])[1]) <= _PARENT_WORDS:
            groups[-1].append(block)
        else:
            groups.append([block])
    return groups


def _split_block(block_type: str, text: str) -> Iterator[tuple[int, str]]:
    """Split a block into retrieval units that fit the embedding context (#228).

    Each comes with its position in text, counted without white space.
    """
    parts = [(0, text)]
    if block_type not in _ATOMIC_TYPES and _word_count(text) > _CHILD_WORDS:
        parts = []
        for start, sub in _split_sentences(text, _CHILD_WORDS, overlap_words=_CHILD_OVERLAP):
            words = sub.split()
            if len(words) <= _CHILD_MAX_WORDS:
                parts.append((start, sub.strip()))
                continue
            # A single long sentence. The last words need no window when the one before has them.
            step = _CHILD_MAX_WORDS - _CHILD_OVERLAP
            for j in range(0, len(words) - _CHILD_OVERLAP, step):
                parts.append((start, " ".join(words[j : j + _CHILD_MAX_WORDS])))
                start += sum(map(len, words[j : j + step]))
    for start, part in parts:
        for segment in _split_by_tokens(part):
            yield start, segment
            start += _bare_length(segment)


def _fits_child(text: str) -> bool:
    return _word_count(text) <= _CHILD_WORDS and _estimate_tokens(text) <= _CHILD_MAX_TOKENS


def _start_with_context(text: str, start: int, end: int, min_words: int) -> int:
    """Move the start of a short segment back, to a sentence if possible, until it is not short."""
    window = max(0, start - 6 * _CHILD_MAX_TOKENS)  # more characters than a child can have
    starts = [m.end() for m in _BREAK_RE.finditer(text, window, start)]
    sentence = next((s for s in reversed(starts) if _word_count(text[s:end]) >= min_words), None)
    if sentence is not None and _fits_child(text[sentence:end]):
        return sentence
    words = [window + m.start() for m in re.finditer(r"\S+", text[window:start])]
    missing = min_words - _word_count(text[start:end])
    if len(words) > missing and _fits_child(text[words[-missing]:end]):
        return words[-missing]
    return start


def _split_children(blocks: list[tuple[str, str]], min_words: int) -> list[tuple[str, str]]:
    """Split the blocks of a parent into (type, text) retrieval units, each a part of its text.

    A short unit joins the one before it. When that one is full, it repeats its last words.
    """
    block_type, text = _join_blocks(blocks)
    if _fits_child(text):
        blocks = [(block_type, text)]
    segments: list[tuple[str, int, str]] = []  # type, position without white space, text
    block_start = 0
    lead: list[tuple[str, str]] = []  # short blocks that open the next unit
    for block in blocks:
        lead.append(block)
        first_type, body = _join_blocks(lead)
        if block is not blocks[-1] and _is_short(first_type, body, min_words):
            continue
        for position, segment in _split_block(block[0], body):
            joined = position == 0 and len(lead) > 1
            if joined or not _is_caption(block[0], segment):  # a short text must not go with a caption
                kind = first_type if joined else block[0]
                segments.append((kind, block_start + position, segment))
        block_start += _bare_length(body)
        lead = []

    children: list[tuple[str, str]] = []
    last_start = last_end = 0
    places = [i for i, char in enumerate(text) if not char.isspace()]
    for kind, position, segment in segments:
        start, end = places[position], places[position + _bare_length(segment) - 1] + 1
        if children and _is_short(kind, segment, min_words):
            if end <= last_end or not any(map(str.isalnum, segment)):
                continue
            joined_kind, _ = _join_blocks([children[-1], (kind, segment)])
            if _fits_child(text[last_start:end]):
                start = last_start
                kind, segment = joined_kind, text[start:end]
                children.pop()
            elif (context := _start_with_context(text, start, end, min_words)) < start:
                start = context
                kind, segment = joined_kind, text[start:end]
        children.append((kind, segment))
        last_start, last_end = start, end
    return children


def build_parent_child_chunks(
    pages: list[dict],
    doc_id: str,
    is_slides: bool = False,
) -> tuple[list[dict], list[dict], list[dict]]:
    """Chunking gerarchico: parent (1200 parole) → child (150 parole).

    I child chunk sono le unità di retrieval indicizzate in QVAC.
    I parent chunk forniscono contesto esteso al LLM dopo il retrieval.

    Oltre ai chunk, raccoglie gli eventi sezione in ordine di documento:
    ogni heading markdown produce {"title", "level", "page_start",
    "page_end", "parent_chunk_ids"}; i parent generati prima del primo
    heading finiscono in una sezione preambolo con title="". La lista
    piatta viene annidata da build_section_tree().

    Un testo breve si unisce a un vicino della stessa sezione e della stessa pagina,
    così la citazione nomina la pagina giusta. Senza vicini resta un chunk a sé.

    is_slides=True applies the per-slide minimum: a slide is a unit on its
    own, and one with almost no text besides its title is dropped.

    Ritorna (parent_chunks, child_chunks, section_events).
    """
    parents: list[dict] = []
    children: list[dict] = []
    section_events: list[dict] = []
    current_section = ""
    pending_heading = ""
    section_blocks: list[tuple[str, str]] = []  # of the current section, on the current page
    min_words = _MIN_WORDS_SLIDE if is_slides else _MIN_WORDS

    def _record_parent_in_section(parent: dict) -> None:
        if not section_events:
            # Content before the first heading — untitled preamble section.
            section_events.append({
                "title": "",
                "level": 1,
                "page_start": parent["citation_page"],
                "page_end": parent["citation_page"],
                "parent_chunk_ids": [],
            })
        event = section_events[-1]
        event["parent_chunk_ids"].append(parent["id"])
        event["page_end"] = max(event["page_end"], parent["citation_page"])

    def _flush_section(page: int) -> None:
        for group in _group_short_blocks(section_blocks, min_words):
            _, parent_text = _join_blocks(group)
            parent = _make_parent(doc_id, len(parents), page, parent_text, current_section)
            parents.append(parent)
            _record_parent_in_section(parent)
            children.extend(
                _make_child(parent["id"], doc_id, page, k, text, current_section, chunk_type=kind)
                for k, (kind, text) in enumerate(_split_children(group, min_words))
            )
        section_blocks.clear()

    for page_data in pages:
        page_num = page_data["page"]
        if is_slides:  # a slide has its own title
            pending_heading = ""

        for block in _split_into_blocks(page_data["text"]):
            btype = block["type"]
            btext = block["text"].strip()

            if btype == "heading":
                _flush_section(page_num)
                _hashes = re.match(r'^#{1,4}', btext)
                level = len(_hashes.group(0)) if _hashes else 1
                heading_text = re.sub(r'^#{1,4}\s+', '', btext).strip()
                current_section = heading_text
                pending_heading = btext
                section_events.append({
                    "title": _clean_section_title(heading_text),
                    "level": level,
                    "page_start": page_num,
                    "page_end": page_num,
                    "parent_chunk_ids": [],
                })
                continue

            full_text = f"{pending_heading}\n\n{btext}" if pending_heading else btext
            if is_slides:
                title_words = 0 if btype == "table" else _word_count(pending_heading)
                if _is_short(btype, full_text, title_words + _MIN_WORDS_SLIDE):
                    continue
            elif not _has_content(btype, btext):
                continue
            elif _is_caption(btype, btext):
                # Never joined: a long one is stored for the preview, but it is no search result.
                if _is_short(btype, btext, min_words):
                    continue
                _flush_section(page_num)
                section_blocks.append((btype, full_text))
                _flush_section(page_num)
                pending_heading = ""
                continue
            pending_heading = ""

            # Suddividi in parent block (nessun overlap tra parent)
            section_blocks.extend(
                (btype, part.strip())
                for part in _split_paragraph(full_text, _PARENT_WORDS, overlap_words=0)
            )

        _flush_section(page_num)

    return parents, children, section_events


def build_section_tree(section_events: list[dict]) -> list[dict]:
    """Annida gli eventi sezione piatti in un albero per livello heading.

    Ogni nodo: {"title", "level", "page_start", "page_end",
    "parent_chunk_ids", "children"}. Un heading di livello L diventa figlio
    dell'ultimo heading aperto con livello < L (stack-based, ordine di
    documento). page_end è propagato bottom-up sui discendenti, così lo span
    di un capitolo copre tutte le sue sottosezioni.

    È la fonte della struttura per il course builder (outline generation):
    parent_chunk_ids àncora ogni sezione ai ChunkParent da cui generare.
    """
    roots: list[dict] = []
    stack: list[dict] = []

    for event in section_events:
        node = {**event, "parent_chunk_ids": list(event["parent_chunk_ids"]), "children": []}
        while stack and stack[-1]["level"] >= node["level"]:
            stack.pop()
        if stack:
            stack[-1]["children"].append(node)
        else:
            roots.append(node)
        stack.append(node)

    def _propagate_page_end(node: dict) -> int:
        for child in node["children"]:
            node["page_end"] = max(node["page_end"], _propagate_page_end(child))
        page_end: int = node["page_end"]
        return page_end

    for root in roots:
        _propagate_page_end(root)

    return roots


def build_section_events_from_parents(parent_rows: list) -> list[dict]:
    """Backfill: ricostruisce eventi sezione piatti dalle righe ChunkParent.

    Per i documenti ingestionati prima dell'introduzione del section tree il
    file sorgente può non esistere più (run() lo elimina a fine pipeline),
    ma chunk_parent conserva citation_section e citation_page per parent.
    Raggruppando le run consecutive della stessa sezione (righe ordinate per
    id, che codifica l'ordine di documento) si ottiene un albero piatto di
    livello 1 — senza gerarchia heading, ma sufficiente per l'outline.
    """
    events: list[dict] = []
    for row in parent_rows:
        title = _clean_section_title(row.citation_section)
        page = row.citation_page or 0
        if not events or events[-1]["title"] != title:
            events.append({
                "title": title,
                "level": 1,
                "page_start": page,
                "page_end": page,
                "parent_chunk_ids": [],
            })
        event = events[-1]
        event["parent_chunk_ids"].append(row.id)
        event["page_end"] = max(event["page_end"], page)
    return events


# ---------------------------------------------------------------------------
# Stage 4 — Quality filter
# ---------------------------------------------------------------------------

def filter_chunks(chunks: list[dict], is_slides: bool = False) -> list[dict]:
    """Scarta chunk di qualità insufficiente.

    Criteri di scarto:
    - Testi senza contenuto (separatori, numeri di pagina)
    - Slide con meno di _MIN_WORDS_SLIDE parole (_MIN_WORDS_TABLE per le tabelle)
    """
    result = []
    for c in chunks:
        text = c["text"]
        kind = c.get("chunk_type", "paragraph")

        if _is_short(kind, text, _MIN_WORDS_SLIDE) if is_slides else not _has_content(kind, text):
            continue

        result.append(c)

    return result


# ---------------------------------------------------------------------------
# Contextual chunk enrichment (Anthropic method — RAG_CONTEXTUAL_CHUNKS=true)
# ---------------------------------------------------------------------------

def _enrich_with_context(
    child_chunks: list[dict],
    doc_summary: str,
    qvac_url: str,
) -> list[dict]:
    """Prepend a short AI-generated context sentence to each child chunk before embedding.

    Calls QVAC /generate once per chunk. Each chunk whose enrichment call fails
    is returned unchanged (fail-open: best-effort, never blocks ingest).
    Only active when RAG_CONTEXTUAL_CHUNKS=true.
    """
    _PROMPT = (
        "Scrivi in una frase (max 25 parole) il contesto di questo estratto: "
        "indica l'argomento e la sezione. Usa la stessa lingua del testo."
    )
    enriched: list[dict] = []
    for chunk in child_chunks:
        chunk_text = chunk["text"]
        ctx_input = f"Documento:\n{doc_summary[:400]}\n\nEstratto:\n{chunk_text[:600]}"
        try:
            with httpx.Client(timeout=_CONTEXTUAL_TIMEOUT) as client:
                resp = client.post(
                    f"{qvac_url}/generate",
                    json={"question": _PROMPT, "context": [{"label": "estratto", "text": ctx_input}]},
                )
                resp.raise_for_status()
                ctx_sentence = resp.json().get("answer", "").strip()
        except Exception as exc:
            logger.debug("Contextual enrichment skipped for chunk %s: %s", chunk.get("id"), exc)
            ctx_sentence = ""

        if ctx_sentence and 5 < len(ctx_sentence) < 300:
            enriched.append({**chunk, "text": f"{ctx_sentence}\n\n{chunk_text}"})
        else:
            enriched.append(chunk)

    logger.info(
        "Contextual enrichment done for %d chunks (%d enriched)",
        len(child_chunks),
        sum(1 for o, n in zip(child_chunks, enriched) if o["text"] != n["text"]),
    )
    return enriched


# ---------------------------------------------------------------------------
# BM25 index
# ---------------------------------------------------------------------------

class KeywordIndexDamagedError(RuntimeError):
    """The saved corpus of a course cannot be read, so it cannot be updated."""


def _replace_file(path: Path, data: bytes) -> None:
    """Write a whole file in one step: a stop in the middle leaves the old one."""
    temporary = path.with_name(f"{path.name}.tmp")
    with temporary.open("wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    temporary.replace(path)


def _build_bm25_index(child_chunks: list[dict], workspace: str, doc_id: str) -> None:
    """Replace one document's entries in the workspace's BM25 files.

    corpus.json holds the child chunks of every document in the course. An empty
    child_chunks removes the document; the files go away with the last one.
    """
    try:
        from rank_bm25 import BM25Okapi
    except ImportError:
        logger.warning("rank_bm25 non installato — BM25 index non costruito")
        return
    from filelock import FileLock  # noqa: PLC0415

    corpus_path = QVAC_INGEST_DIR / f"{workspace}_corpus.json"
    bm25_path = QVAC_INGEST_DIR / f"{workspace}_bm25.pkl"
    if not child_chunks and not corpus_path.exists():
        return

    # API workers and the ARQ worker rewrite these files: without the lock, one
    # update can overwrite another and lose or restore a document.
    with FileLock(QVAC_INGEST_DIR / f"{workspace}_bm25.lock"):
        corpus: dict[str, dict] = {}
        if corpus_path.exists():
            try:
                with corpus_path.open(encoding="utf-8") as f:
                    corpus = json.load(f)
            except ValueError as exc:
                # An empty corpus here would drop every other document of the course.
                raise KeywordIndexDamagedError(f"Keyword index {corpus_path} is damaged: {exc}") from exc

        # Rimuovi entry stale per questo doc_id (gestione re-ingest)
        corpus = {cid: info for cid, info in corpus.items() if info.get("doc_id") != doc_id}

        # Aggiungi nuovi child chunk
        for c in child_chunks:
            corpus[c["id"]] = {
                "text": c["text"],
                "label": c["citation_label"],
                "page": c["citation_page"],
                "slide": c.get("citation_slide", 0),
                "section": c["citation_section"],
                "doc_id": c["doc_id"],
                "parent_id": c.get("parent_id", ""),
            }

        if not corpus:  # BM25Okapi cannot index an empty corpus
            bm25_path.unlink(missing_ok=True)
            corpus_path.unlink(missing_ok=True)
            return

        _replace_file(corpus_path, json.dumps(corpus, ensure_ascii=False).encode())

        from app.services.hybrid_search import TOKENIZER_VERSION, _tokenize  # noqa: PLC0415
        ids = list(corpus.keys())
        tokenized = [_tokenize(corpus[i]["text"]) for i in ids]
        bm25 = BM25Okapi(tokenized)

        import pickle
        _replace_file(bm25_path, pickle.dumps({"ids": ids, "bm25": bm25, "tokenizer": TOKENIZER_VERSION}))

    logger.info("BM25 index aggiornato per workspace '%s': %d chunk totali", workspace, len(ids))


# ---------------------------------------------------------------------------
# Parent DB helpers
# ---------------------------------------------------------------------------

def _save_parents_to_db(parents: list[dict], course_id: str, db) -> None:
    """Salva i parent chunk nella tabella ChunkParent (upsert per id)."""
    for p in parents:
        existing = db.query(ChunkParent).filter_by(id=p["id"]).first()
        if existing:
            existing.text = p["text"]
            existing.course_id = course_id
            existing.citation_label = p["citation_label"]
            existing.citation_page = p["citation_page"]
            existing.citation_section = p["citation_section"]
        else:
            db.add(ChunkParent(
                id=p["id"],
                doc_id=p["doc_id"],
                course_id=course_id,
                text=p["text"],
                citation_label=p["citation_label"],
                citation_page=p["citation_page"],
                citation_section=p["citation_section"],
            ))
    db.commit()
    logger.debug("Saved %d parent chunks to DB for course '%s'", len(parents), course_id)


def _lock_document(document_id: str, db) -> None:
    """Make another run of the same document wait until this transaction ends.

    Always the first lock of a transaction that writes parents, so that two cannot deadlock.
    """
    db.query(CourseDocument.id).filter_by(id=document_id).with_for_update().first()


def _delete_old_parents(document_id: str, parents: list[dict], db) -> None:
    """Remove the parents that only an earlier run of the document had. The caller commits."""
    current = {p["id"] for p in parents}
    for row in db.query(ChunkParent).filter_by(doc_id=document_id):
        if row.id not in current:
            db.delete(row)
    db.flush()  # the session does not autoflush


# ---------------------------------------------------------------------------
# JSONL helpers
# ---------------------------------------------------------------------------

def _write_jsonl(chunks: list[dict], document_id: str) -> Path:
    QVAC_INGEST_DIR.mkdir(parents=True, exist_ok=True)
    out_path = QVAC_INGEST_DIR / f"{document_id}_contingency.jsonl"
    with out_path.open("w", encoding="utf-8") as f:
        for chunk in chunks:
            f.write(json.dumps(chunk) + "\n")
    logger.debug("Wrote %d chunks to %s", len(chunks), out_path)
    return out_path


# ---------------------------------------------------------------------------
# QVAC ingest
# ---------------------------------------------------------------------------

# The model service indexes one document at a time. Waiting here, a document spends its time
# limit on its own indexing and not in the queue behind the others.
_qvac_turn = Lock()


def _qvac_ingest(jsonl_path: Path, workspace: str, rebuild: bool = False) -> str:
    """POST the JSONL path to QVAC for embedding + indexing.

    Returns the document's indexing_status: "indexed" on success,
    "qvac_pending" when QVAC is unreachable or its models are not ready
    (BM25-only until a reindex),
    "qvac_failed" when QVAC rejected the batch.
    Timeout configurable via QVAC_INGEST_TIMEOUT env (default 3600s: a whole book on a CPU).
    """
    try:
        timeout = float(os.getenv("QVAC_INGEST_TIMEOUT", "3600"))
        base_url = qvac_router.resolve("retrieval").base_url
        with _qvac_turn, httpx.Client(timeout=timeout) as client:
            resp = client.post(
                f"{base_url}/ingest",
                json={"jsonlPath": str(jsonl_path), "workspace": workspace, "rebuild": rebuild},
            )
            resp.raise_for_status()
            logger.info("QVAC ingest accepted — workspace '%s', status %d", workspace, resp.status_code)
            return "indexed"
    except httpx.HTTPStatusError as exc:
        if qvac_router.models_not_ready(exc):
            logger.warning("QVAC models are not ready, skipping QVAC ingest: %s", exc)
            return "qvac_pending"
        logger.error("QVAC rejected the ingest for workspace '%s': %s", workspace, exc)
        return "qvac_failed"
    except httpx.HTTPError as exc:
        logger.warning("QVAC service unavailable, skipping QVAC ingest: %s", exc)
        return "qvac_pending"


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------

def _set_stage(doc: CourseDocument, stage: DocumentProcessingStage, db) -> None:
    doc.processing_stage = stage
    db.commit()


def _mark_error(doc: CourseDocument, message: str, db) -> None:
    doc.status = DocumentStatus.ERROR
    doc.processing_stage = DocumentProcessingStage.ERROR
    doc.error_message = message
    db.commit()


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def run(
    document_id: str,
    course_id: str,
    filename: str,
    file_path: str,
    material_type: str = "lecture",
) -> None:
    """Execute the full ingestion pipeline for an uploaded document."""
    logger.info("Pipeline starting for document %s (%s)", document_id, filename)

    with get_db_context() as db:
        doc = document_repo.get_by_id(db, document_id)
        if doc is None:
            logger.error("Document %s not found — aborting pipeline", document_id)
            return

        ext = Path(filename).suffix.lower()
        if ext not in SUPPORTED_EXTENSIONS:
            _mark_error(doc, f"Unsupported file type '{ext}'. Accepted: PDF, PPTX, DOCX, MD, TXT.", db)
            return

        try:
            # ------------------------------------------------------------------
            # Stage 1 — PARSING (page-by-page)
            # ------------------------------------------------------------------
            _set_stage(doc, DocumentProcessingStage.PARSING, db)

            if ext in (".docx", ".pptx") and not office_file_fits(file_path):
                _mark_error(doc, OFFICE_FILE_TOO_LARGE_ERROR, db)
                return

            if ext == ".pdf":
                if _USE_DOCLING:
                    try:
                        pages, page_count = _parse_pdf_with_docling(file_path)
                        parser_used = "docling"
                    except Exception as exc:
                        logger.warning(
                            "Docling failed for %s (%s) — falling back to pymupdf4llm",
                            document_id, exc,
                        )
                        pages, page_count = parse_pdf_pages(file_path)
                        parser_used = "pymupdf4llm-page-chunks"
                else:
                    pages, page_count = parse_pdf_pages(file_path)
                    parser_used = "pymupdf4llm-page-chunks"
            elif ext == ".pptx":
                pages, page_count = parse_pptx_pages(file_path)
                parser_used = "python-pptx"
            elif ext in {".md", ".txt"}:
                with open(file_path, "r", encoding="utf-8", errors="replace") as f:
                    raw_text = f.read()
                # Plain text has no pages: the whole file is one page
                pages = [{"page": 1, "text": raw_text}]
                page_count = 1
                parser_used = "utf8-text-reader"
            else:
                pages, page_count = parse_docx_pages(file_path)
                parser_used = "python-docx"

            logger.info("Parsed %d pages for %s", len(pages), document_id)

            # ------------------------------------------------------------------
            # Stage 2 — CLEANING (PDF only; PPTX/DOCX are already clean)
            # ------------------------------------------------------------------
            if ext == ".pdf":
                boilerplate = detect_boilerplate(pages)
                if boilerplate:
                    logger.info("Detected %d boilerplate lines for %s", len(boilerplate), document_id)
                pages = [
                    {"page": p["page"], "text": clean_page(p["text"], boilerplate)}
                    for p in pages
                ]

            # ------------------------------------------------------------------
            # Stage 3 — CHUNKING (parent-child hierarchy)
            # ------------------------------------------------------------------
            _set_stage(doc, DocumentProcessingStage.CHUNKING, db)
            parent_chunks, raw_children, section_events = build_parent_child_chunks(
                pages, document_id, is_slides=ext == ".pptx"
            )

            # ------------------------------------------------------------------
            # Stage 3b — QUALITY FILTER (child chunks only)
            # ------------------------------------------------------------------
            chunks = filter_chunks(raw_children, is_slides=ext == ".pptx")
            if ext == ".pptx":
                for chunk in (*parent_chunks, *chunks):
                    chunk["citation_slide"] = chunk["citation_page"]
                    chunk["citation_label"] = f"Slide {chunk['citation_page']}"
            dropped = len(raw_children) - len(chunks)
            logger.info(
                "Parent-child for %s: %d parents, %d children raw → %d after filter (%d dropped)",
                document_id, len(parent_chunks), len(raw_children), len(chunks), dropped,
            )

            # ------------------------------------------------------------------
            # Stage 3c — CONTEXTUAL ENRICHMENT (opt-in: RAG_CONTEXTUAL_CHUNKS=true)
            # ------------------------------------------------------------------
            if _RAG_CONTEXTUAL_CHUNKS and chunks:
                doc_summary = "\n".join(p["text"][:200] for p in pages[:3])
                logger.info(
                    "Contextual enrichment enabled — enriching %d chunks for %s",
                    len(chunks), document_id,
                )
                enrichment_url = qvac_router.resolve("precompute").base_url
                chunks = _enrich_with_context(chunks, doc_summary, enrichment_url)

            # ------------------------------------------------------------------
            # Stage 3e — NO EXTRACTABLE TEXT: nothing to index
            # ------------------------------------------------------------------
            if not chunks:
                filtered_out = bool(raw_children) or _has_extracted_text(pages, ext)
                logger.warning(
                    "No indexable chunks in %s (ext=%s, raw_children=%d, filtered_out=%s)",
                    document_id, ext, len(raw_children), filtered_out,
                )
                doc.chunk_count = 0
                doc.parser_used = parser_used
                doc.page_count = page_count if page_count else None
                _mark_error(doc, _no_text_error_for_ext(ext, filtered_out=filtered_out), db)
                return

            # ------------------------------------------------------------------
            # Stage 3d — SAVE PARENTS TO DB
            # ------------------------------------------------------------------
            # One commit: the sources of the lessons always name the stored rows.
            from app.services.outline_staleness_service import move_sources
            _lock_document(document_id, db)
            move_sources(db, course_id, document_id, [(p["id"], p["text"]) for p in parent_chunks])
            _save_parents_to_db(parent_chunks, course_id, db)

            # ------------------------------------------------------------------
            # Stage 5 — INDEXING
            # ------------------------------------------------------------------
            _set_stage(doc, DocumentProcessingStage.INDEXING, db)

            # QVAC is the sole dense index. ChromaDB was removed because its
            # embedded server has unresolved pre-auth code-injection issues.
            jsonl_path = _write_jsonl(chunks, document_id)
            indexing_status = _qvac_ingest(jsonl_path, workspace=course_id, rebuild=False)

            # ------------------------------------------------------------------
            # Stage 6b — BM25 index update (sparse retrieval)
            # ------------------------------------------------------------------
            try:
                _build_bm25_index(chunks, course_id, document_id)
            except KeywordIndexDamagedError:
                raise  # the document would look ready and be missing from the keyword search
            except Exception as exc:
                logger.warning("BM25 index build failed for %s: %s", document_id, exc)

            # ------------------------------------------------------------------
            # Finalise DB record
            # ------------------------------------------------------------------
            full_text = "\n\n".join(p["text"] for p in pages)
            sections = list(dict.fromkeys(          # dedup preserving order
                c["citation_section"] for c in chunks if c["citation_section"]
            ))[:20]
            sample = [
                {
                    "text": c["text"][:300],
                    "label": c["citation_label"],
                    "section": c["citation_section"],
                }
                for c in chunks[:5]
            ]

            # Chunks and BM25 are usable without the dense index, so the
            # document is READY; indexing_status reports the QVAC outcome.
            doc.status = DocumentStatus.READY
            doc.processing_stage = DocumentProcessingStage.DONE
            doc.indexing_status = indexing_status
            doc.chunk_count = len(chunks)
            doc.parser_used = parser_used
            doc.page_count = page_count if page_count else None
            doc.extracted_text_preview = full_text[:500]
            doc.sections_json = json.dumps(sections)
            doc.section_tree_json = json.dumps(build_section_tree(section_events))
            doc.sample_chunks_json = json.dumps(sample)
            # Only here: a run that fails before this point keeps the earlier parents.
            _lock_document(document_id, db)
            _delete_old_parents(document_id, parent_chunks, db)
            from app.services.outline_staleness_service import mark_overlapping_new_source
            mark_overlapping_new_source(db, document_id)
            db.commit()
            # Cached answers do not know the new material.
            cache_service.invalidate_course(course_id)

            logger.info(
                "Pipeline done for %s — %d chunks, parser=%s, indexing_status=%s",
                document_id, len(chunks), parser_used, indexing_status,
            )

            # Keep the original for authenticated source previews and retries.
            # document_service.delete_document removes it when the document is deleted.

        except Exception as exc:
            db.rollback()
            if document_repo.get_by_id(db, document_id) is None:
                # Deleted while this ingest was running: a commit above failed on
                # the missing row. Remove what was written after the deletion.
                logger.info("Document %s was deleted during its ingest", document_id)
                db.query(ChunkParent).filter(ChunkParent.doc_id == document_id).delete()
                db.commit()
                from app.services.document_service import remove_document_artifacts  # noqa: PLC0415
                remove_document_artifacts(course_id, document_id)
                return
            logger.exception("Pipeline failed for %s: %s", document_id, exc)
            if isinstance(exc, KeywordIndexDamagedError):
                message = KEYWORD_INDEX_DAMAGED_ERROR
            elif doc.processing_stage == DocumentProcessingStage.PARSING:
                message = UNREADABLE_FILE_ERROR
            else:
                message = PROCESSING_FAILED_ERROR
            _mark_error(doc, message, db)


# ---------------------------------------------------------------------------
# QVAC-only reindex — retries the QVAC ingest step without re-parsing
# ---------------------------------------------------------------------------

def reindex_qvac(document_id: str, course_id: str) -> None:
    """Retry QVAC ingest for a document whose indexing_status is 'qvac_pending' or 'qvac_failed'."""
    jsonl_path = QVAC_INGEST_DIR / f"{document_id}_contingency.jsonl"
    if not jsonl_path.exists():
        logger.warning("Cannot reindex %s: JSONL not found at %s", document_id, jsonl_path)
        return

    with get_db_context() as db:
        doc = document_repo.get_by_id(db, document_id)
        if doc is None:
            logger.error("Document %s not found — aborting reindex", document_id)
            return

        # The workspace holds the whole course: rebuilding it from one document
        # would drop the vectors of every other document.
        doc.indexing_status = _qvac_ingest(jsonl_path, workspace=course_id, rebuild=False)
        db.commit()
        cache_service.invalidate_course(course_id)
        logger.info("Reindex QVAC for %s: indexing_status=%s", document_id, doc.indexing_status)
