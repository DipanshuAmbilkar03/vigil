"""Build a readable, structured view of the indexed policy corpus.

The vector store keeps retrieval chunks; the console wants complete clauses
grouped by document, with owner/revision metadata and the honest synthetic-demo
notice attached. This module reconstructs that view without re-reading files,
so it works for both bundled and API-ingested documents.
"""

from __future__ import annotations

import re
from collections import OrderedDict
from pathlib import Path

from vigil.agent.tools import quote_supported
from vigil.policy_rules import clause_hazards, clause_matches_hazard
from vigil.schemas import (
    ChunkRecord,
    IncidentReport,
    PolicyClause,
    PolicyDocument,
    PolicyLibrary,
)

SYNTHETIC_NOTICE = (
    "The bundled Meridian Construction manual and traffic plan are a synthetic "
    "demonstration corpus — not statutory text and not a substitute for 29 CFR "
    "or local regulations. Ingest your own controlled documents before "
    "relying on ClearCite for compliance decisions."
)


def source_display_name(source: str) -> str:
    stem = Path(source).stem
    words = re.sub(r"[-_]+", " ", stem).strip()
    return words.title() if words else "Policy document"


def merge_clause_text(chunks: list[ChunkRecord]) -> str:
    """Reconstruct one clause from overlapping chunks without duplicating words."""
    if not chunks:
        return ""
    words = chunks[0].text.split()
    for chunk in chunks[1:]:
        next_words = chunk.text.split()
        overlap = 0
        for size in range(min(len(words), len(next_words)), 0, -1):
            if words[-size:] == next_words[:size]:
                overlap = size
                break
        words.extend(next_words[overlap:])
    return " ".join(words)


def build_policy_library(records: list[ChunkRecord]) -> PolicyLibrary:
    """Group chunk records into documents and complete clauses, in ingest order."""
    by_source: OrderedDict[str, list[ChunkRecord]] = OrderedDict()
    for record in records:
        by_source.setdefault(record.source, []).append(record)

    documents: list[PolicyDocument] = []
    clause_total = 0
    for source, source_chunks in by_source.items():
        by_clause: OrderedDict[str, list[ChunkRecord]] = OrderedDict()
        for chunk in source_chunks:
            by_clause.setdefault(chunk.clause_id, []).append(chunk)

        clauses: list[PolicyClause] = []
        for clause_id, chunks in by_clause.items():
            first = chunks[0]
            text = merge_clause_text(chunks)
            clauses.append(
                PolicyClause(
                    chunk_id=first.chunk_id,
                    clause_id=clause_id,
                    title=first.title,
                    text=text,
                    source=source,
                    section_path=first.section_path or first.title,
                    document_title=first.document_title,
                    document_owner=first.document_owner,
                    document_revision=first.document_revision,
                    document_status=first.document_status,
                    synthetic=first.synthetic,
                    hazards=clause_hazards(first.title, text),
                )
            )

        first = source_chunks[0]
        title = first.document_title or source_display_name(source)
        documents.append(
            PolicyDocument(
                title=title,
                source=source,
                owner=first.document_owner,
                revision=first.document_revision,
                status=first.document_status,
                synthetic=first.synthetic,
                clause_count=len(clauses),
                clauses=clauses,
            )
        )
        clause_total += len(clauses)

    synthetic = any(document.synthetic for document in documents)
    return PolicyLibrary(
        documents=documents,
        clause_count=clause_total,
        synthetic=synthetic,
        notice=SYNTHETIC_NOTICE if synthetic else "",
    )


def hydrate_report_citations(report: IncidentReport, records: list[ChunkRecord]) -> IncidentReport:
    """Fill in clause text/metadata for reports stored before enrichment existed."""
    if not report.citations or all(citation.text for citation in report.citations):
        return report
    clauses = {
        clause.clause_id: clause
        for document in build_policy_library(records).documents
        for clause in document.clauses
    }
    citations = []
    for citation in report.citations:
        clause = clauses.get(citation.clause_id)
        if citation.text or clause is None:
            citations.append(citation)
            continue
        quote_ok = quote_supported(citation.quote, clause.text)
        citations.append(
            citation.model_copy(
                update={
                    "title": clause.title or citation.title,
                    "source": clause.source or citation.source,
                    "text": clause.text,
                    "section_path": clause.section_path,
                    "document_title": clause.document_title,
                    "document_owner": clause.document_owner,
                    "document_revision": clause.document_revision,
                    "document_status": clause.document_status,
                    "synthetic": clause.synthetic,
                    "verified": quote_ok,
                    "quote_verified": quote_ok,
                    "applicable": clause_matches_hazard(report.hazard, clause.title, clause.text),
                }
            )
        )
    return report.model_copy(update={"citations": citations})
