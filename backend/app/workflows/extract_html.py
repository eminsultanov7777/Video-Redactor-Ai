"""Deterministic HTML-to-text extractor ``html-text/1`` (M3.1 spec §10.2).

A pure function of the raw snapshot bytes and the extractor version, using only the standard-library
:class:`html.parser.HTMLParser`:

* content of ``script``, ``style``, ``noscript``, ``template`` and ``iframe`` is removed (nesting is tracked), as are
  comments, declarations and processing instructions; attributes are never read;
* character references and entities are decoded (``convert_charrefs=True``);
* text inside one block is whitespace-normalised (every run of Unicode whitespace, including NBSP, becomes one
  space) and stripped; block elements are separated by ``"\\n\\n"``; inline elements do not break text;
* the result is capped at :data:`MAX_CHARACTERS`; a capped result ends with an explicit truncation marker and
  ``truncated`` is set, so truncation is visible, never silent.

The output depends only on the input bytes, this module's version and the standard library's parser. Golden tests
pin it; if a Python upgrade ever changed the output, the fix is a new extractor version, never a silent change.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from html.parser import HTMLParser

from app.runtime.interpreter import unsupported_python_message

EXTRACTOR_ID = "html-text/1"
MAX_CHARACTERS = 200_000
TRUNCATION_MARKER = f"\n\n[TRUNCATED at {MAX_CHARACTERS} characters]"

SKIPPED_ELEMENTS = frozenset({"script", "style", "noscript", "template", "iframe"})
BLOCK_ELEMENTS = frozenset({
    "address", "article", "aside", "blockquote", "body", "br", "caption", "dd", "details", "dialog", "div", "dl",
    "dt", "fieldset", "figcaption", "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "head",
    "header", "hgroup", "hr", "html", "li", "main", "nav", "ol", "p", "pre", "section", "summary", "table",
    "tbody", "td", "tfoot", "th", "thead", "title", "tr", "ul",
})
_WHITESPACE = re.compile(r"\s+")


class ExtractionError(ValueError):
    """The raw bytes cannot be extracted (not UTF-8)."""


@dataclass(frozen=True)
class ExtractionResult:
    extractor: str
    text: str
    truncated: bool

    @property
    def data(self) -> bytes:
        """The exact bytes stored as the extraction artifact (UTF-8)."""
        return self.text.encode("utf-8")

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.data).hexdigest()

    @property
    def size_bytes(self) -> int:
        return len(self.data)


class _Extractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        # Keep the actual skipped-tag nesting. A shared depth counter lets a mismatched close
        # (for example </iframe> inside <template>) release hidden content prematurely.
        self._skip_stack: list[str] = []
        self._buffer: list[str] = []
        self.blocks: list[str] = []

    def _flush(self) -> None:
        text = _WHITESPACE.sub(" ", "".join(self._buffer)).strip()
        self._buffer = []
        if text:
            self.blocks.append(text)

    def handle_starttag(self, tag: str, attrs) -> None:  # attrs are deliberately ignored
        if self._skip_stack:
            if tag in SKIPPED_ELEMENTS:
                self._skip_stack.append(tag)
            return
        if tag in SKIPPED_ELEMENTS:
            self._skip_stack.append(tag)
        elif tag in BLOCK_ELEMENTS:
            self._flush()

    def handle_startendtag(self, tag: str, attrs) -> None:
        # HTMLParser reports ``<script/>`` here, but the slash does not make a non-void
        # HTML element empty. Keep suppression active through its matching close or EOF.
        if tag in SKIPPED_ELEMENTS:
            self._skip_stack.append(tag)
        elif not self._skip_stack and tag in BLOCK_ELEMENTS:  # e.g. <br/>, <hr/>
            self._flush()

    def handle_endtag(self, tag: str) -> None:
        if self._skip_stack:
            # Ignore mismatched closes while suppressed. Only the matching top element can
            # reduce the stack; malformed nesting therefore remains hidden until safely closed or EOF.
            if tag == self._skip_stack[-1]:
                self._skip_stack.pop()
            return
        if tag in BLOCK_ELEMENTS:
            self._flush()

    def handle_data(self, data: str) -> None:
        if not self._skip_stack:
            self._buffer.append(data)

    # Comments, declarations, processing instructions and unknown declarations are dropped (base no-ops).

    def finish(self) -> str:
        self.close()
        self._flush()
        return "\n\n".join(self.blocks)


def extract_html_text(raw: bytes) -> ExtractionResult:
    """Extract ``html-text/1`` text from the raw (UTF-8) snapshot bytes."""
    runtime_problem = unsupported_python_message()
    if runtime_problem:
        raise ExtractionError(f"HTML extraction is disabled: {runtime_problem}")
    try:
        source = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ExtractionError("the HTML snapshot is not valid UTF-8") from None
    parser = _Extractor()
    parser.feed(source)
    text = parser.finish()
    if len(text) > MAX_CHARACTERS:
        visible_characters = MAX_CHARACTERS - len(TRUNCATION_MARKER)
        return ExtractionResult(EXTRACTOR_ID, text[:visible_characters] + TRUNCATION_MARKER, True)
    return ExtractionResult(EXTRACTOR_ID, text, False)


#: Extractors by version. A later version is added here, never by changing an existing one.
EXTRACTORS = {EXTRACTOR_ID: extract_html_text}

__all__ = ["EXTRACTORS", "EXTRACTOR_ID", "MAX_CHARACTERS", "TRUNCATION_MARKER", "ExtractionError",
           "ExtractionResult", "extract_html_text"]
