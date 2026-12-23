from __future__ import annotations

from pathlib import Path

import pytest

from vigil.rag.chunker import chunk_sections, parse_markdown

POLICY_DIR = Path(__file__).resolve().parents[1] / "data" / "policies"
MANUAL = POLICY_DIR / "site-safety-manual.md"


def test_parse_markdown_extracts_clauses() -> None:
    sections = parse_markdown(MANUAL.read_text(encoding="utf-8"), str(MANUAL))
    ids = {section.clause_id for section in sections}
    assert "HCS-2.2" in ids
    assert "HCS-5.2" in ids
    assert len(sections) >= 15


def test_parse_markdown_keeps_titles() -> None:
    sections = parse_markdown(MANUAL.read_text(encoding="utf-8"), str(MANUAL))
    head = next(section for section in sections if section.clause_id == "HCS-2.2")
    assert head.title.lower() == "head protection"
    assert "chin strap" in head.text


def test_chunks_never_span_clauses() -> None:
    sections = parse_markdown(MANUAL.read_text(encoding="utf-8"), str(MANUAL))
    chunks = chunk_sections(sections, max_words=120, overlap=20)
    by_clause = {section.clause_id: section.text.split() for section in sections}
    for chunk in chunks:
        assert chunk.clause_id in by_clause
        # Every word in the chunk comes from that clause, in order.
        haystack = " ".join(by_clause[chunk.clause_id])
        assert chunk.text in haystack


def test_long_sections_are_split_with_overlap() -> None:
    body = " ".join(f"word{i}" for i in range(400))
    sections = parse_markdown(f"## HCS-9.9 Long clause\n\n{body}", "synthetic.md")
    chunks = chunk_sections(sections, max_words=100, overlap=20)
    assert len(chunks) > 1
    first, second = chunks[0].text.split(), chunks[1].text.split()
    assert first[-20:] == second[:20]


def test_one_chunk_per_short_clause() -> None:
    sections = parse_markdown("## HCS-1.1 Short\n\nTwo words.", "x.md")
    chunks = chunk_sections(sections)
    assert len(chunks) == 1
    assert chunks[0].clause_id == "HCS-1.1"


def test_invalid_chunk_sizes_rejected() -> None:
    sections = parse_markdown("## HCS-1.1 X\n\nbody", "x.md")
    with pytest.raises(ValueError):
        chunk_sections(sections, max_words=10)
    with pytest.raises(ValueError):
        chunk_sections(sections, max_words=100, overlap=100)


def test_document_heading_is_metadata_not_a_clause() -> None:
    """The H1 title/front matter must never become a citable pseudo-clause."""
    sections = parse_markdown(MANUAL.read_text(encoding="utf-8"), str(MANUAL))
    ids = {section.clause_id for section in sections}
    assert "Meridian" not in ids
    assert "HCS-2.5" in ids
    assert all(
        section.document_title == "Meridian Construction — Site Safety Manual"
        for section in sections
    )
    assert all(section.document_owner == "HSE Manager" for section in sections)
    assert all(section.document_revision == "v3.2" for section in sections)
    assert all(section.document_status == "controlled copy" for section in sections)
    assert all(section.synthetic for section in sections)


def test_chunks_carry_document_metadata() -> None:
    sections = parse_markdown(MANUAL.read_text(encoding="utf-8"), str(MANUAL))
    chunks = chunk_sections(sections)
    head = next(chunk for chunk in chunks if chunk.clause_id == "HCS-2.2")
    assert head.document_title == "Meridian Construction — Site Safety Manual"
    assert head.synthetic is True


def test_mask_clause_is_retrievable_in_the_corpus() -> None:
    sections = parse_markdown(MANUAL.read_text(encoding="utf-8"), str(MANUAL))
    mask = next(section for section in sections if section.clause_id == "HCS-2.5")
    assert "face covering" in mask.text.lower()
    assert "mask" in mask.text.lower()


def test_document_without_headings_still_ingests() -> None:
    sections = parse_markdown("Just some policy text with no heading.", "notes.txt")
    assert len(sections) == 1
    assert sections[0].clause_id == "NOTES"
