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

_HEADING_RE = re.compile(r"^#{1,4}\s+(\S+)\s+(.+?)\s*$", re.MULTILINE)


@dataclass(frozen=True)
class ParsedSection:
    clause_id: str
    title: str
    text: str
    source: str


def _normalise(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def parse_markdown(text: str, source: str) -> list[ParsedSection]:
    """Split a markdown policy file into clauses keyed by `## <clause-id> <title>`."""
    matches = list(_HEADING_RE.finditer(text))
    if not matches:
        body = _normalise(text)
        return [
            ParsedSection(clause_id=_fallback_id(source), title=source, text=body, source=source)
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
