"""Verification of extracted-text evidence (``extract_quote``, M3.1 spec §10.3).

This is the second locator family. Raw evidence (``text_quote``, ``char_range``, ``page``, ``section``) stays with the
M3.0-B ``_check_locator``, which is **not** modified or reused here: an extracted quote is never presented as raw
evidence.

:func:`verify_extract_quote` is pure. It is given the raw snapshot bytes, the extraction bytes and the recorded
metadata (as the later ``snapshot_extractions`` record and the ``source_snapshots`` row will hold them), and it accepts
the quote only if **all** of these hold:

1. the raw bytes match the recorded raw SHA-256 and size, and the snapshot is ``text/html``;
2. the extraction record names a supported extractor, the expected one if given, and was made from this exact raw
   snapshot (``record.snapshot_sha256 == raw_sha256``);
3. the extraction bytes match the recorded extraction SHA-256 and size;
4. re-running that extractor on the raw bytes reproduces the extraction **byte for byte** (proof of derivation);
5. the quote is 1–2,000 characters, contains no credential-like value, and occurs as an **exact** substring of the
   extraction text (no whitespace or case normalisation).

It returns the values the evidence row stores: the locator (the quote), ``excerpt_sha256``, ``extraction_sha256``
and ``extractor``. Persistence is a later step (migration 0008).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from app.research.common import ResearchValidationError, reject_credentials
from app.workflows.extract_html import EXTRACTORS, ExtractionError

MAX_QUOTE_CHARACTERS = 2000
EXTRACTABLE_CONTENT_TYPES = frozenset({"text/html"})


class ExtractedEvidenceError(ValueError):
    """The extracted evidence failed verification. ``code`` is stable and never contains source text."""

    CODES = frozenset({"raw_integrity", "unsupported_content_type", "unsupported_extractor", "extractor_mismatch",
                       "wrong_snapshot", "extraction_integrity", "derivation_mismatch", "quote_invalid",
                       "quote_missing"})

    def __init__(self, code: str, message: str) -> None:
        if code not in self.CODES:
            raise ValueError(f"unknown extracted-evidence error code {code!r}")
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ExtractionRecord:
    """The recorded metadata of one extraction (the future ``snapshot_extractions`` row)."""

    extractor: str
    snapshot_sha256: str
    sha256: str
    size_bytes: int


@dataclass(frozen=True)
class VerifiedExtractQuote:
    locator: str
    excerpt_sha256: str
    extraction_sha256: str
    extractor: str


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def verify_extract_quote(*, raw: bytes, raw_sha256: str, raw_size_bytes: int, raw_content_type: str,
                         extraction: bytes, record: ExtractionRecord, quote: str,
                         expected_extractor: str | None = None) -> VerifiedExtractQuote:
    if len(raw) != raw_size_bytes or _sha256(raw) != raw_sha256:
        raise ExtractedEvidenceError("raw_integrity", "the raw snapshot does not match its recorded SHA-256 and size")
    if raw_content_type not in EXTRACTABLE_CONTENT_TYPES:
        raise ExtractedEvidenceError("unsupported_content_type",
                                     "extracted evidence is only defined for text/html snapshots")
    extractor = EXTRACTORS.get(record.extractor)
    if extractor is None:
        raise ExtractedEvidenceError("unsupported_extractor", "the extraction names an unknown extractor version")
    if expected_extractor is not None and record.extractor != expected_extractor:
        raise ExtractedEvidenceError("extractor_mismatch", "the extraction was made by a different extractor version")
    if record.snapshot_sha256 != raw_sha256:
        raise ExtractedEvidenceError("wrong_snapshot", "the extraction was made from a different raw snapshot")
    if len(extraction) != record.size_bytes or _sha256(extraction) != record.sha256:
        raise ExtractedEvidenceError("extraction_integrity",
                                     "the extraction artifact does not match its recorded SHA-256 and size")
    try:
        derived = extractor(raw).data
    except ExtractionError:
        raise ExtractedEvidenceError("derivation_mismatch", "the raw snapshot cannot be re-extracted") from None
    if derived != extraction:
        raise ExtractedEvidenceError("derivation_mismatch",
                                     "re-extracting the raw snapshot does not reproduce the extraction byte for byte")
    if not isinstance(quote, str) or not 1 <= len(quote) <= MAX_QUOTE_CHARACTERS:
        raise ExtractedEvidenceError("quote_invalid", f"the quote must be 1 to {MAX_QUOTE_CHARACTERS} characters")
    try:
        reject_credentials({"quote": quote})
    except ResearchValidationError:
        raise ExtractedEvidenceError("quote_invalid", "the quote appears to contain a credential") from None
    if quote not in extraction.decode("utf-8"):
        raise ExtractedEvidenceError("quote_missing", "the quote does not occur exactly in the extracted text")
    return VerifiedExtractQuote(locator=quote, excerpt_sha256=_sha256(quote.encode("utf-8")),
                                extraction_sha256=record.sha256, extractor=record.extractor)


__all__ = ["ExtractedEvidenceError", "ExtractionRecord", "MAX_QUOTE_CHARACTERS", "VerifiedExtractQuote",
           "verify_extract_quote"]
