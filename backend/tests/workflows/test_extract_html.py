"""Deterministic extractor ``html-text/1`` (M3.1 spec §10.2)."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.workflows.extract_html import (
    EXTRACTOR_ID, EXTRACTORS, MAX_CHARACTERS, TRUNCATION_MARKER, ExtractionError, extract_html_text,
)

GOLDEN = Path(__file__).resolve().parents[1] / "fixtures" / "html_text"
CASES = sorted(path.stem for path in GOLDEN.glob("*.html"))


@pytest.mark.parametrize("case", CASES)
def test_golden_fixtures_are_reproduced_byte_for_byte(case):
    result = extract_html_text((GOLDEN / f"{case}.html").read_bytes())
    assert result.data == (GOLDEN / f"{case}.txt").read_bytes()
    assert result.extractor == EXTRACTOR_ID and result.truncated is False


def test_golden_cases_cover_the_required_kinds():
    assert {"basic", "entities", "scripts_comments", "nested_blocks", "malformed", "empty", "whitespace_only",
            "template_mismatched_close", "noscript_mismatched_close", "nested_skipped_mismatched_close"} <= set(CASES)


def test_mismatched_closes_never_release_suppressed_template_or_noscript_content():
    for case in ("template_mismatched_close", "noscript_mismatched_close", "nested_skipped_mismatched_close"):
        text = extract_html_text((GOLDEN / f"{case}.html").read_bytes()).text
        assert "LEAK" not in text and "hidden" not in text and "nested" not in text
        assert text == (GOLDEN / f"{case}.txt").read_text(encoding="utf-8")


# Hand-written expectations: the golden files were produced by the extractor, these pin the intended behaviour.

def test_basic_document():
    text = extract_html_text((GOLDEN / "basic.html").read_bytes()).text
    assert text == ("Newswire: Trailer 2\n\nGrand Theft Auto VI\n\nComing to PlayStation 5 and Xbox Series X|S."
                    "\n\nLeonida\n\nVice City")


def test_entities_are_decoded():
    text = extract_html_text((GOLDEN / "entities.html").read_bytes()).text
    assert text.startswith("Tom & Jerry <3 \"quoted\" 'single' © 2026 \U0001F40A café\n\n")
    assert "&amp;" not in text and "&lt;" not in text and "bare & ampersand" in text


def test_scripts_styles_comments_noscript_template_iframe_and_pis_are_removed():
    text = extract_html_text((GOLDEN / "scripts_comments.html").read_bytes()).text
    assert text == "Visible start Visible end\n\nAfter"
    for hidden in ("not text", "previous instructions", "color", "comment", "Enable JavaScript", "template text",
                   "frame text", "processing instruction", "evil.example"):
        assert hidden not in text


def test_nested_blocks_inline_elements_and_breaks():
    text = extract_html_text((GOLDEN / "nested_blocks.html").read_bytes()).text
    assert text.startswith("Deep inline nested text\n\nQuoted\n\nline two\n\nline three\n\nName\n\nLucia")
    assert text.endswith("preformatted text")  # whitespace is normalised in every block, including <pre>


def test_malformed_html_and_an_unclosed_script():
    text = extract_html_text((GOLDEN / "malformed.html").read_bytes()).text
    assert "Second paragraph" in text and "Text after broken tag" in text
    assert text.endswith("Before unclosed script") and "hidden" not in text and "never closed" not in text


def test_attributes_are_never_emitted():
    text = extract_html_text(b'<p title="SECRET-ATTR" data-x="y" onclick="steal()">Body</p>').text
    assert text == "Body"


@pytest.mark.parametrize("raw", [b"", b"   \n\t ", b"<html><body><script>x()</script></body></html>", b"<!-- only -->"])
def test_empty_or_contentless_input_gives_empty_text(raw):
    result = extract_html_text(raw)
    assert result.text == "" and result.data == b"" and result.truncated is False


def test_whitespace_runs_including_nbsp_become_one_space_within_a_block():
    assert extract_html_text("<p> a    b\n\n\tc </p>".encode()).text == "a b c"


def test_blocks_are_separated_by_exactly_two_newlines_and_the_result_is_stripped():
    assert extract_html_text(b"\n\n<div>one</div>\n\n\n<div>two</div>\n\n").text == "one\n\ntwo"


def test_truncation_is_explicit_and_recorded():
    raw = ("<p>" + "a" * (MAX_CHARACTERS + 50) + "</p>").encode()
    result = extract_html_text(raw)
    assert result.truncated is True
    assert result.text == "a" * (MAX_CHARACTERS - len(TRUNCATION_MARKER)) + TRUNCATION_MARKER
    assert result.text.endswith("[TRUNCATED at 200000 characters]")
    assert len(result.text) <= MAX_CHARACTERS


def test_exactly_at_the_cap_is_not_truncated():
    result = extract_html_text(("<p>" + "b" * MAX_CHARACTERS + "</p>").encode())
    assert result.truncated is False and len(result.text) == MAX_CHARACTERS
    assert len(result.text) <= MAX_CHARACTERS


def test_output_is_deterministic_and_hash_matches_bytes():
    raw = (GOLDEN / "basic.html").read_bytes()
    first, second = extract_html_text(raw), extract_html_text(raw)
    assert first == second and first.sha256 == second.sha256
    import hashlib
    assert first.sha256 == hashlib.sha256(first.data).hexdigest() and first.size_bytes == len(first.data)


def test_non_utf8_input_is_refused():
    with pytest.raises(ExtractionError):
        extract_html_text(b"caf\xe9")


def test_the_registry_of_extractors_is_versioned():
    assert EXTRACTORS == {"html-text/1": extract_html_text}
