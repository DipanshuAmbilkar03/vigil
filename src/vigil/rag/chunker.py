"""Policy document parsing and chunking.

Chunking is clause-aware: a chunk never spans two regulation clauses, because
a citation must point at exactly one clause. Generic recursive splitters get
this wrong and it shows up later as unverifiable quotes.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from vigil.schemas import ChunkRecord

_H1_RE = re.compile(r"^#\s+(.+?)\s*$", re.MULTILINE)
_CLAUSE_HEADING_RE = re.compile(r"^#{2,4}\s+(\S+)\s+(.+?)\s*$", re.MULTILINE)
_METADATA_RE = re.compile(
    r"^\*\*Document owner:\*\*\s*([^·\n]+?)"
    r"(?:\s*·\s*\*\*Revision:\*\*\s*([^·\n]+?))?"
    r"(?:\s*·\s*\*\*Status:\*\*\s*([^\n]+?))?\s*$",
    re.MULTILINE | re.IGNORECASE,
)


@dataclass(frozen=True)
class ParsedSection:
    clause_id: str
    title: str
    text: str
    source: str
    document_title: str = ""
    document_owner: str = ""
    document_revision: str = ""
    document_status: str = ""
    synthetic: bool = False


def _normalise(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _document_metadata(text: str) -> tuple[str, str, str, str, bool]:
    title_match = _H1_RE.search(text)
    meta_match = _METADATA_RE.search(text)
    title = _normalise(title_match.group(1)) if title_match else ""
    owner = revision = status = ""
    if meta_match:
        owner = _normalise(meta_match.group(1) or "")
        revision = _normalise(meta_match.group(2) or "")
        status = _normalise(meta_match.group(3) or "")
    synthetic = "synthetic corpus" in text.lower() or "synthetic companion" in text.lower()
    return title, owner, revision, status, synthetic


def parse_markdown(text: str, source: str) -> list[ParsedSection]:
    """Split a markdown policy file into clauses keyed by `## <clause-id> <title>`.

    The document's `#` heading and front matter are metadata, not a clause: a
    citation must always resolve to a real numbered provision.
    """
    document_title, owner, revision, doc_status, synthetic = _document_metadata(text)
    matches = list(_CLAUSE_HEADING_RE.finditer(text))
    if not matches:
        body = _normalise(text)
        return [
            ParsedSection(
                clause_id=_fallback_id(source),
                title=source,
                text=body,
                source=source,
                document_title=document_title,
                document_owner=owner,
                document_revision=revision,
                document_status=doc_status,
                synthetic=synthetic,
            )
        ]

    sections: list[ParsedSection] = []
    for index, match in enumerate(matches):
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        body = _normalise(text[start:end])
        if not body:
            continue
        sections.append(
            ParsedSection(
                clause_id=match.group(1).strip(".#"),
                title=_normalise(match.group(2)),
                text=body,
                source=source,
                document_title=document_title,
                document_owner=owner,
                document_revision=revision,
                document_status=doc_status,
                synthetic=synthetic,
            )
        )
    return sections


def _fallback_id(source: str) -> str:
    stem = source.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    return re.sub(r"[^A-Za-z0-9._-]+", "-", stem).upper() or "DOC-1"


def chunk_sections(
    sections: list[ParsedSection],
    *,
    max_words: int = 160,
    overlap: int = 30,
) -> list[ChunkRecord]:
    """Word-window chunks bounded by section edges."""
    if max_words < 20:
        raise ValueError("max_words must be >= 20")
    if not 0 <= overlap < max_words:
        raise ValueError("overlap must be in [0, max_words)")

    chunks: list[ChunkRecord] = []
    for section in sections:
        words = section.text.split()
        if not words:
            continue
        step = max_words - overlap
        start = 0
        part = 0
        while start < len(words):
            window = words[start : start + max_words]
            body = " ".join(window)
            digest = hashlib.blake2b(body.encode("utf-8"), digest_size=6).hexdigest()
            chunks.append(
                ChunkRecord(
                    chunk_id=f"{section.clause_id}#{part}-{digest}",
                    clause_id=section.clause_id,
                    title=section.title,
                    text=body,
                    source=section.source,
                    section_path=section.title,
                    document_title=section.document_title,
                    document_owner=section.document_owner,
                    document_revision=section.document_revision,
                    document_status=section.document_status,
                    synthetic=section.synthetic,
                )
            )
            part += 1
            if start + max_words >= len(words):
                break
            start += step
    return chunks


def clause_of(chunks: list[ChunkRecord]) -> dict[str, ChunkRecord]:
    """Best (first) chunk per clause, used when building citation candidates."""
    seen: dict[str, ChunkRecord] = {}
    for chunk in chunks:
        seen.setdefault(chunk.clause_id, chunk)
    return seen
