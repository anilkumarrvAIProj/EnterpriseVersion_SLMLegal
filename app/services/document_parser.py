"""
app/services/document_parser.py
────────────────────────────────
Extracts clean text from PDF, DOCX, and TXT files.
Handles chunking for contracts longer than the model context window.

Chunk strategy:
- Split at paragraph boundaries (double newline)
- Target chunk size: 3000 tokens (~2400 words)
- Overlap: 200 tokens between chunks to avoid missing cross-boundary clauses
- Returns list of chunks with character offset tracking
"""
import re
from dataclasses import dataclass
from pathlib import Path

import pdfplumber
from docx import Document as DocxDocument


# ── Constants ────────────────────────────────────────────────
CHUNK_SIZE_CHARS   = 8000   # ~2000 tokens at ~4 chars/token
CHUNK_OVERLAP_CHARS = 500   # overlap to catch cross-boundary clauses
MIN_CHUNK_CHARS    = 200    # don't create tiny orphan chunks


@dataclass
class TextChunk:
    text:       str
    chunk_index: int
    char_start: int
    char_end:   int
    page_hint:  int | None = None   # approximate page for this chunk


@dataclass
class ParsedDocument:
    full_text:   str
    chunks:      list[TextChunk]
    page_count:  int | None
    char_count:  int
    word_count:  int
    file_type:   str
    page_map:    list[int] = None   # char offset where each page starts


def parse_document(file_path: str) -> ParsedDocument:
    """
    Main entry point. Parses any supported file type.
    Returns ParsedDocument with full text and chunks.
    """
    path = Path(file_path)
    ext = path.suffix.lstrip(".").lower()

    if ext == "pdf":
        return _parse_pdf(path)
    elif ext == "docx":
        return _parse_docx(path)
    elif ext == "txt":
        return _parse_txt(path)
    else:
        raise ValueError(f"Unsupported file type: .{ext}")


# ── PDF ──────────────────────────────────────────────────────
def _parse_pdf(path: Path) -> ParsedDocument:
    pages_text = []
    page_boundaries = []  # char offset where each page starts
    offset = 0

    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            text = page.extract_text() or ""
            text = _clean_text(text)
            page_boundaries.append(offset)
            pages_text.append(text)
            offset += len(text) + 1

    full_text = "\n".join(pages_text)
    chunks = _make_chunks(full_text, page_boundaries)

    return ParsedDocument(
        full_text=full_text,
        chunks=chunks,
        page_count=len(pages_text),
        char_count=len(full_text),
        word_count=len(full_text.split()),
        file_type="pdf",
        page_map=page_boundaries,
    )


# ── DOCX ─────────────────────────────────────────────────────
def _parse_docx(path: Path) -> ParsedDocument:
    doc = DocxDocument(str(path))
    paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]
    full_text = _clean_text("\n\n".join(paragraphs))
    chunks = _make_chunks(full_text, page_boundaries=None)

    return ParsedDocument(
        full_text=full_text,
        chunks=chunks,
        page_count=None,
        char_count=len(full_text),
        word_count=len(full_text.split()),
        file_type="docx",
        page_map=[0],
    )


# ── TXT ──────────────────────────────────────────────────────
def _parse_txt(path: Path) -> ParsedDocument:
    full_text = _clean_text(path.read_text(encoding="utf-8", errors="replace"))
    chunks = _make_chunks(full_text, page_boundaries=None)

    return ParsedDocument(
        full_text=full_text,
        chunks=chunks,
        page_count=None,
        char_count=len(full_text),
        word_count=len(full_text.split()),
        file_type="txt",
        page_map=[0],
    )


# ── Chunking ─────────────────────────────────────────────────
def _make_chunks(
    text: str,
    page_boundaries: list[int] | None,
) -> list[TextChunk]:
    """
    Splits text into overlapping chunks at paragraph boundaries.
    Tracks character offsets for later extraction mapping.
    """
    if len(text) <= CHUNK_SIZE_CHARS:
        # Short document — single chunk
        return [TextChunk(
            text=text,
            chunk_index=0,
            char_start=0,
            char_end=len(text),
            page_hint=1,
        )]

    # Split at paragraph boundaries
    paragraphs = re.split(r'\n\s*\n', text)
    chunks = []
    current_chunk_parts = []
    current_start = 0
    current_len = 0
    pos = 0

    for para in paragraphs:
        para_len = len(para) + 2  # +2 for the \n\n separator

        if current_len + para_len > CHUNK_SIZE_CHARS and current_chunk_parts:
            # Emit current chunk
            chunk_text = "\n\n".join(current_chunk_parts)
            chunk_end = current_start + len(chunk_text)

            chunks.append(TextChunk(
                text=chunk_text,
                chunk_index=len(chunks),
                char_start=current_start,
                char_end=chunk_end,
                page_hint=_page_for_offset(current_start, page_boundaries),
            ))

            # Start new chunk with overlap
            # Keep last N chars of previous chunk for context
            overlap_text = chunk_text[-CHUNK_OVERLAP_CHARS:] if len(chunk_text) > CHUNK_OVERLAP_CHARS else chunk_text
            current_chunk_parts = [overlap_text, para] if overlap_text else [para]
            current_start = max(0, chunk_end - CHUNK_OVERLAP_CHARS)
            current_len = len(overlap_text) + para_len
        else:
            current_chunk_parts.append(para)
            current_len += para_len

        pos += para_len

    # Emit final chunk
    if current_chunk_parts:
        chunk_text = "\n\n".join(current_chunk_parts)
        chunks.append(TextChunk(
            text=chunk_text,
            chunk_index=len(chunks),
            char_start=current_start,
            char_end=current_start + len(chunk_text),
            page_hint=_page_for_offset(current_start, page_boundaries),
        ))

    return chunks if chunks else [TextChunk(
        text=text, chunk_index=0, char_start=0, char_end=len(text)
    )]


def _page_for_offset(offset: int, boundaries: list[int] | None) -> int | None:
    """Returns the 1-indexed page number for a given character offset."""
    if not boundaries:
        return None
    page = 1
    for i, boundary in enumerate(boundaries):
        if offset >= boundary:
            page = i + 1
        else:
            break
    return page


# ── Text cleaning ─────────────────────────────────────────────
def _clean_text(text: str) -> str:
    """Normalises whitespace and removes junk characters."""
    # Collapse excessive whitespace within lines
    text = re.sub(r'[ \t]+', ' ', text)
    # Normalise line endings
    text = re.sub(r'\r\n', '\n', text)
    # Collapse more than 2 consecutive newlines
    text = re.sub(r'\n{3,}', '\n\n', text)
    # Strip leading/trailing whitespace
    return text.strip()
