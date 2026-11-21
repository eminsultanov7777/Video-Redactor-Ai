"""Extracted-evidence verification (M3.1 spec §10.3; tests T-HTML-1 to T-HTML-3, pure parts)."""

from __future__ import annotations

import hashlib
from types import SimpleNamespace

import pytest

from app.research.common import ResearchValidationError
from app.research.packages import EvidenceInput, _check_locator
from app.workflows.evidence import ExtractedEvidenceError, ExtractionRecord, verify_extract_quote
from app.workflows.extract_html import extract_html_text

RAW = b"<html><body><p>Tom &amp; Jerry   visit <b>Vice City</b>.</p><script>steal()</script></body></html>"
RAW_SHA = hashlib.sha256(RAW).hexdigest()
EXTRACTION = extract_html_text(RAW)


def _record(**changes) -> ExtractionRecord:
    values = {"extractor": "html-text/1", "snapshot_sha256": RAW_SHA, "sha256": EXTRACTION.sha256,
              "size_bytes": EXTRACTION.size_bytes, **changes}
    return ExtractionRecord(**values)


def _verify(*, raw: bytes = RAW, extraction: bytes = EXTRACTION.data, record: ExtractionRecord | None = None,
            quote: str = "Tom & Jerry visit Vice City.", content_type: str = "text/html", **kwargs):
    return verify_extract_quote(raw=raw, raw_sha256=RAW_SHA, raw_size_bytes=len(RAW), raw_content_type=content_type,
                                extraction=extraction, record=record or _record(), quote=quote, **kwargs)


def test_a_quote_of_extracted_text_verifies_and_keeps_raw_provenance():
    assert EXTRACTION.text == "Tom & Jerry visit Vice City."
    verified = _verify(expected_extractor="html-text/1")
    assert verified.locator == "Tom & Jerry visit Vice City."
    assert verified.excerpt_sha256 == hashlib.sha256(b"Tom & Jerry visit Vice City.").hexdigest()
    assert verified.extraction_sha256 == EXTRACTION.sha256 and verified.extractor == "html-text/1"


def test_t_html_1_the_same_quote_is_refused_as_raw_text_quote_evidence():
    """Extracted text does not occur in the raw HTML; the unmodified M3.0-B _check_locator must refuse it."""
    snapshot = SimpleNamespace(content_type="text/html")
    item = EvidenceInput(snapshot_id="x", relation="supports", locator_type="text_quote", locator="Tom & Jerry")
    with pytest.raises(ResearchValidationError, match="does not occur"):
        _check_locator("claims[1].evidence[1]", item, snapshot, RAW)
    assert _verify(quote="Tom & Jerry").locator == "Tom & Jerry"


@pytest.mark.parametrize(("kwargs", "code"), [
    ({"raw": RAW + b" "}, "raw_integrity"),
    ({"content_type": "text/plain"}, "unsupported_content_type"),
    ({"record": _record(extractor="html-text/9")}, "unsupported_extractor"),
    ({"record": _record(snapshot_sha256="0" * 64)}, "wrong_snapshot"),
    ({"extraction": EXTRACTION.data + b"!"}, "extraction_integrity"),
    ({"record": _record(size_bytes=EXTRACTION.size_bytes + 1)}, "extraction_integrity"),
], ids=["raw-tampered", "not-html", "unknown-extractor", "other-snapshot", "extraction-tampered", "size-mismatch"])
def test_t_html_2_integrity_and_provenance_failures(kwargs, code):
    with pytest.raises(ExtractedEvidenceError) as caught:
        _verify(**kwargs)
    assert caught.value.code == code


def test_t_html_2_an_extraction_that_is_self_consistent_but_not_derived_is_refused():
    forged = b"Tom & Jerry visit Vice City. Forged addition."
    record = _record(sha256=hashlib.sha256(forged).hexdigest(), size_bytes=len(forged))
    with pytest.raises(ExtractedEvidenceError) as caught:
        _verify(extraction=forged, record=record, quote="Forged addition.")
    assert caught.value.code == "derivation_mismatch"


def test_the_expected_extractor_must_match():
    with pytest.raises(ExtractedEvidenceError) as caught:
        _verify(expected_extractor="html-text/2")
    assert caught.value.code == "extractor_mismatch"


@pytest.mark.parametrize("quote", ["Tom &  Jerry", "tom & jerry", "Tom & Jerry visit Vice City. ", "steal()",
                                   "Tom &amp; Jerry", "Jerry   visit"],
                         ids=["extra-space", "case", "trailing-space", "removed-script", "raw-entity", "raw-whitespace"])
def test_t_html_3_near_misses_are_refused_never_fuzzily_accepted(quote):
    with pytest.raises(ExtractedEvidenceError) as caught:
        _verify(quote=quote)
    assert caught.value.code == "quote_missing"


@pytest.mark.parametrize("quote", ["", "x" * 2001, "password=hunter2hunter2"])
def test_invalid_quotes_are_refused(quote):
    with pytest.raises(ExtractedEvidenceError) as caught:
        _verify(quote=quote)
    assert caught.value.code == "quote_invalid"


def test_error_messages_never_contain_source_text():
    with pytest.raises(ExtractedEvidenceError) as caught:
        _verify(quote="Vice City secret quote that is missing")
    assert "Vice City" not in str(caught.value)
