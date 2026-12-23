from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path

from vigil.embeddings import Embedder
from vigil.rag.chunker import ParsedSection, chunk_sections, parse_markdown
from vigil.rag.store import VectorStore
from vigil.schemas import IngestResult

SUPPORTED_SUFFIXES = {".md", ".txt", ".pdf"}


def _pdf_sections(path: Path) -> list[ParsedSection]:
    """Naive PDF segmentation: one section per page.

    Good enough for single-clause-per-page manuals. The upgrade path is a real
    layout parser (docling / unstructured) that recovers clause headings; that
    is deliberately out of scope for v1 and documented as such.
    """
    import pymupdf

    doc_title = re.sub(r"[-_]+", " ", path.stem).strip().title()
    sections: list[ParsedSection] = []
    with pymupdf.open(path) as doc:
        for page_number, page in enumerate(doc, start=1):
            text = re.sub(r"\s+", " ", page.get_text()).strip()
            if not text:
                continue
            first_line = text.split(".")[0][:80]
            sections.append(
                ParsedSection(
                    clause_id=f"{path.stem.upper()}-P{page_number}",
                    title=first_line or f"Page {page_number}",
                    text=text,
                    source=str(path),
                    document_title=doc_title,
                )
            )
    return sections


def parse_file(path: Path) -> list[ParsedSection]:
    suffix = path.suffix.lower()
    if suffix in {".md", ".txt"}:
        return parse_markdown(path.read_text(encoding="utf-8", errors="replace"), str(path))
    if suffix == ".pdf":
        return _pdf_sections(path)
    raise ValueError(f"unsupported file type: {path.suffix}")


def _expand(paths: Sequence[Path | str]) -> list[Path]:
    files: list[Path] = []
    for raw in paths:
        path = Path(raw)
        if path.is_dir():
            files.extend(
                candidate
                for candidate in sorted(path.rglob("*"))
                if candidate.is_file() and candidate.suffix.lower() in SUPPORTED_SUFFIXES
            )
        elif path.is_file():
            files.append(path)
        else:
            raise FileNotFoundError(f"no such policy path: {path}")
    unique = sorted({file.resolve(): file for file in files}.values())
    if not unique:
        raise FileNotFoundError("no supported policy files found")
    return unique


def ingest_files(
    paths: Sequence[Path | str],
    store: VectorStore,
    embedder: Embedder,
    *,
    max_words: int = 160,
    overlap: int = 30,
    replace: bool = False,
) -> IngestResult:
    files = _expand(paths)
    if replace:
        store.clear()

    sections: list[ParsedSection] = []
    for file in files:
        sections.extend(parse_file(file))

    chunks = chunk_sections(sections, max_words=max_words, overlap=overlap)
    if not chunks:
        return IngestResult(files=len(files), chunks=0, backend=store.backend, sources=[])

    vectors = embedder.embed([chunk.text for chunk in chunks])
    store.upsert(chunks, vectors)

    return IngestResult(
        files=len(files),
        chunks=len(chunks),
        backend=store.backend,
        sources=sorted({chunk.source for chunk in chunks}),
    )


def ingest_text(
    text: str,
    source: str,
    store: VectorStore,
    embedder: Embedder,
    *,
    max_words: int = 160,
    overlap: int = 30,
) -> IngestResult:
    sections = parse_markdown(text, source)
    chunks = chunk_sections(sections, max_words=max_words, overlap=overlap)
    if chunks:
        store.upsert(chunks, embedder.embed([chunk.text for chunk in chunks]))
    return IngestResult(
        files=1,
        chunks=len(chunks),
        backend=store.backend,
        sources=sorted({chunk.source for chunk in chunks}),
    )
