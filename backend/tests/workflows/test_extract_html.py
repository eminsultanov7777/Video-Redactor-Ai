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
            "template_mismatched_close", "noscript_mismatched_close", "nested_skipped_mismatched_close",
            "selfclosing_skipped_matching", "selfclosing_skipped_nested", "selfclosing_skipped_in_block",
            *(f"selfclosing_{tag}_unclosed" for tag in ("script", "template", "iframe", "noscript", "style"))} \
        <= set(CASES)


def test_mismatched_closes_never_release_suppressed_template_or_noscript_content():
    for case in ("template_mismatched_close", "noscript_mismatched_close", "nested_skipped_mismatched_close"):
        text = extract_html_text((GOLDEN / f"{case}.html").read_bytes()).text
        assert "LEAK" not in text and "hidden" not in text and "nested" not in text
        assert text == (GOLDEN / f"{case}.txt").read_text(encoding="utf-8")


@pytest.mark.parametrize("tag", ("script", "template", "iframe", "noscript", "style"))
def test_self_closing_skipped_elements_suppress_through_matching_close_or_eof(tag):
    unclosed = extract_html_text((GOLDEN / f"selfclosing_{tag}_unclosed.html").read_bytes()).text
    assert unclosed == (GOLDEN / f"selfclosing_{tag}_unclosed.txt").read_text(encoding="utf-8") == ""
    assert "PAYLOAD" not in unclosed


def test_self_closing_skipped_elements_keep_suppression_until_their_matching_close():
    result = extract_html_text((GOLDEN / "selfclosing_skipped_matching.html").read_bytes()).text
    assert result == (GOLDEN / "selfclosing_skipped_matching.txt").read_text(encoding="utf-8")
    assert "PAYLOAD" not in result and result == "after"


def test_nested_self_closing_skipped_elements_remain_suppressed():
    result = extract_html_text((GOLDEN / "selfclosing_skipped_nested.html").read_bytes()).text
    assert result == (GOLDEN / "selfclosing_skipped_nested.txt").read_text(encoding="utf-8") == "after"
    assert "PAYLOAD" not in result


def test_self_closing_skipped_element_inside_visible_block_does_not_leak():
    result = extract_html_text((GOLDEN / "selfclosing_skipped_in_block.html").read_bytes()).text
    assert result == (GOLDEN / "selfclosing_skipped_in_block.txt").read_text(encoding="utf-8") == "a\n\nafter"
    assert "PAYLOAD" not in result


def test_self_closing_void_blocks_remain_empty_block_elements():
    assert extract_html_text(b"<p>a<br/>b<hr/>c</p>").text == "a\n\nb\n\nc"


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


def test_extraction_is_refused_on_an_unpinned_python_patch(monkeypatch):
    from app.workflows import extract_html

    monkeypatch.setattr(extract_html, "unsupported_python_message", lambda: "Unsupported Python 3.13.15")
    with pytest.raises(ExtractionError, match="extraction is disabled"):
        extract_html_text(b"<p>must not be generated</p>")


def test_the_registry_of_extractors_is_versioned():
    assert EXTRACTORS == {"html-text/1": extract_html_text}
