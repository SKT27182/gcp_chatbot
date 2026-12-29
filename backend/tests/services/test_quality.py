# tests/services/test_quality.py
from __future__ import annotations

import pytest

from app.schema import Citation
from app.services.content_sniff import sniff_mime
from app.services.rag_service import citations_used
from app.schema import DocumentError


def test_citations_used_drops_unused() -> None:
    citations = [
        Citation(
            source_number=1,
            document_id="a",
            filename="a.md",
            chunk_id="c1",
            ordinal=0,
            snippet="one",
        ),
        Citation(
            source_number=2,
            document_id="b",
            filename="b.md",
            chunk_id="c2",
            ordinal=1,
            snippet="two",
        ),
    ]
    used = citations_used("The answer is in [2] only.", citations)
    assert [c.document_id for c in used] == ["b"]
    assert citations_used("No markers", citations) == []


def test_sniff_pdf_and_reject_spoof() -> None:
    assert sniff_mime(b"%PDF-1.7 leftover", "application/pdf") == "application/pdf"
    with pytest.raises(DocumentError):
        sniff_mime(b"not a pdf", "application/pdf")
