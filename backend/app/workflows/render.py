"""Deterministic prompt rendering under the gateway limits (M3.1 spec §10.1).

The renderer is a pure function: the same AgentSpec, task values, sources and nonce always produce the same messages
and bytes. Message layout:

1. the **system** message: ``system.md`` exactly as stored;
2. the **task** message: ``user.md.j2`` with strict ``{{ name }}`` substitution. It is never split: over
   ``MAX_MESSAGE_CHARACTERS`` it is refused;
3. one **user** message per source chunk. A source's text is split into chunks of at most :data:`CHUNK_CHARS`
   characters with the fixed boundary priority blank line, newline, whitespace, hard cut. Each chunk is wrapped in
   nonce-delimited markers. Joining a source's chunks reproduces its text exactly; nothing is dropped or truncated.

Refusals are explicit and typed. The message count (``MAX_MESSAGES``) is checked first, before any string is built,
then the total UTF-8 bytes against ``min(spec.max_input_bytes, MAX_PROMPT_BYTES)``. The dry run (stage-start sizing,
:data:`DRY_RUN_NONCE`) and the real render use nonces of the same fixed length, so their byte counts are identical.

Untrusted source text is only ever placed in user messages, between markers whose nonce it cannot predict. Template
substitution is single-pass, so a value containing ``{{ x }}`` is inserted literally and never expanded.
"""

from __future__ import annotations

import json
import re
import secrets
from dataclasses import dataclass
from typing import Literal, Protocol

from app.ai.contracts import MAX_MESSAGE_CHARACTERS, MAX_MESSAGES, MAX_PROMPT_BYTES, MessageRole, PromptMessage

CHUNK_CHARS = 30_000
NONCE_HEX_LENGTH = 32
DRY_RUN_NONCE = "0" * NONCE_HEX_LENGTH
_NONCE = re.compile(rf"^[0-9a-f]{{{NONCE_HEX_LENGTH}}}$")
_PLACEHOLDER = re.compile(r"\{\{\s*([a-z][a-z0-9_]{0,63})\s*\}\}")
_LABEL = re.compile(r"^S[1-9][0-9]{0,2}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_EXTRACTOR = re.compile(r"^[a-z0-9-]{1,32}/[1-9][0-9]{0,5}$")
_CONTENT_TYPES = frozenset({"text/plain", "text/markdown", "text/html", "application/json"})


class SpecLike(Protocol):
    system_prompt: str
    user_template: str
    max_input_bytes: int


class PromptRenderError(ValueError):
    code = "render_error"


class PromptInputTooLargeError(PromptRenderError):
    """``422 input_too_large``: the task message, a source marker or the total bytes exceed a limit."""

    code = "input_too_large"

    def __init__(self, what: str, actual: int, limit: int) -> None:
        super().__init__(f"{what} too large ({actual} > {limit})")
        self.what, self.actual, self.limit = what, actual, limit


class PromptTooManyMessagesError(PromptRenderError):
    """``422 too_many_messages``: the source set exceeds ``MAX_MESSAGES`` messages."""

    code = "too_many_messages"

    def __init__(self, minimum: int, limit: int) -> None:
        super().__init__(f"the prompt would need at least {minimum} messages (limit {limit})")
        # Exact total is intentionally not computed: bounded work stops at the first excess message.
        self.actual, self.limit = minimum, limit


class PromptTemplateError(PromptRenderError):
    code = "template_invalid"


class PromptSourceError(PromptRenderError):
    code = "source_invalid"


@dataclass(frozen=True)
class PromptSource:
    label: str  # bundle-local label, S1, S2, ...; never a database ID
    text: str  # raw text, or the extraction for text/html
    content_type: str
    title: str
    snapshot_sha256: str
    extractor: str | None = None


@dataclass(frozen=True)
class RenderedMessage:
    role: Literal["system", "user"]
    content: str


@dataclass(frozen=True)
class SourceChunk:
    label: str
    part: int
    parts: int
    char_start: int
    char_end: int
    message_index: int


@dataclass(frozen=True)
class RenderedPrompt:
    messages: tuple[RenderedMessage, ...]
    chunks: tuple[SourceChunk, ...]
    nonce: str
    total_bytes: int
    limit_bytes: int

    def to_prompt_messages(self) -> tuple[PromptMessage, ...]:
        """The gateway's ``PromptMessage`` contracts (no gateway call is made here)."""
        return tuple(PromptMessage(role=MessageRole(message.role), content=message.content) for message in self.messages)


def new_nonce() -> str:
    """128 random bits as 32 lowercase hex characters, one per stage run."""
    return secrets.token_hex(NONCE_HEX_LENGTH // 2)


def _iter_chunk_boundaries(text: str, limit: int = CHUNK_CHARS):
    """Yield exact source spans. Consumers may stop early without building an unbounded span list."""
    if limit < 2:
        raise ValueError("limit must be at least 2")
    if len(text) <= limit:
        yield (0, len(text))
        return
    start = 0
    while len(text) - start > limit:
        window = text[start:start + limit]
        cut = None
        position = window.rfind("\n\n")
        if position != -1:
            cut = position + 2
        if cut is None:
            position = window.rfind("\n")
            if position != -1:
                cut = position + 1
        if cut is None:
            for index in range(len(window) - 1, -1, -1):
                if window[index].isspace():
                    cut = index + 1
                    break
        if cut is None:
            cut = limit
        yield (start, start + cut)
        start += cut
    yield (start, len(text))


def chunk_boundaries(text: str, limit: int = CHUNK_CHARS) -> list[tuple[int, int]]:
    """Return all exact spans; bounded rendering uses the iterator and stops at its message budget."""
    return list(_iter_chunk_boundaries(text, limit))


def render_task(template: str, values: dict[str, str]) -> str:
    """Strict single-pass ``{{ name }}`` substitution: every placeholder needs a value and every value is used."""
    names = set(_PLACEHOLDER.findall(template))
    missing = sorted(names - values.keys())
    unused = sorted(values.keys() - names)
    if missing or unused:
        raise PromptTemplateError(f"template placeholders do not match the values (missing {missing}, unused {unused})")
    if any(not isinstance(value, str) for value in values.values()):
        raise PromptTemplateError("template values must be strings")
    leftover = re.sub(_PLACEHOLDER, "", template)
    if "{{" in leftover or "}}" in leftover:
        raise PromptTemplateError("the template contains a malformed placeholder")
    return _PLACEHOLDER.sub(lambda match: values[match.group(1)], template)


def _validate_source(source: PromptSource, nonce: str) -> None:
    if not _LABEL.match(source.label):
        raise PromptSourceError("source labels must be S1, S2, ...")
    if source.content_type not in _CONTENT_TYPES:
        raise PromptSourceError(f"{source.label}: unsupported source content type")
    if not _SHA256.match(source.snapshot_sha256):
        raise PromptSourceError(f"{source.label}: snapshot_sha256 must be 64 lowercase hex characters")
    if source.content_type == "text/html":
        if source.extractor is None or not _EXTRACTOR.match(source.extractor):
            raise PromptSourceError(f"{source.label}: text/html sources must be sent as an extraction")
    elif source.extractor is not None:
        raise PromptSourceError(f"{source.label}: only text/html sources carry an extractor")
    if nonce != DRY_RUN_NONCE and nonce in source.text:
        raise PromptSourceError(f"{source.label}: the source text contains the nonce; render again with a new nonce")


def _markers(source: PromptSource, part: int, parts: int, nonce: str) -> tuple[str, str]:
    title = json.dumps(source.title, ensure_ascii=False)  # one line; quotes and control characters escaped
    start = (f"<<<SOURCE {source.label} part {part}/{parts} nonce={nonce} type={source.content_type} "
             f"extractor={source.extractor or 'none'} title={title} snapshot_sha256={source.snapshot_sha256}>>>")
    end = f"<<<END SOURCE {source.label} part {part}/{parts} nonce={nonce}>>>"
    return start, end


def render_prompt(spec: SpecLike, values: dict[str, str], sources: list[PromptSource], *, nonce: str) -> RenderedPrompt:
    if not _NONCE.match(nonce):
        raise PromptRenderError(f"the nonce must be {NONCE_HEX_LENGTH} lowercase hex characters")
    labels = [source.label for source in sources]
    if len(labels) != len(set(labels)):
        raise PromptSourceError("source labels must be unique")
    for source in sources:
        _validate_source(source, nonce)

    if len(spec.system_prompt) > MAX_MESSAGE_CHARACTERS:
        raise PromptInputTooLargeError("system_message", len(spec.system_prompt), MAX_MESSAGE_CHARACTERS)
    task = render_task(spec.user_template, values)
    if len(task) > MAX_MESSAGE_CHARACTERS:
        raise PromptInputTooLargeError("task_message", len(task), MAX_MESSAGE_CHARACTERS)

    # Count spans lazily and stop as soon as one more source message would exceed the
    # gateway cap. This bounds both work and temporary span storage for hostile/oversized inputs.
    parts_per_source: list[int] = []
    source_message_count = 0
    for source in sources:
        parts = 0
        for _span in _iter_chunk_boundaries(source.text):
            parts += 1
            source_message_count += 1
            if source_message_count + 2 > MAX_MESSAGES:
                raise PromptTooManyMessagesError(source_message_count + 2, MAX_MESSAGES)
        parts_per_source.append(parts)

    messages = [RenderedMessage("system", spec.system_prompt), RenderedMessage("user", task)]
    chunks: list[SourceChunk] = []
    for source, parts in zip(sources, parts_per_source):
        for part, (start, end) in enumerate(_iter_chunk_boundaries(source.text), start=1):
            opening, closing = _markers(source, part, parts, nonce)
            content = f"{opening}\n{source.text[start:end]}\n{closing}"
            if len(content) > MAX_MESSAGE_CHARACTERS:  # only reachable through oversized marker metadata
                raise PromptInputTooLargeError("source_message", len(content), MAX_MESSAGE_CHARACTERS)
            chunks.append(SourceChunk(source.label, part, parts, start, end, len(messages)))
            messages.append(RenderedMessage("user", content))

    limit = min(spec.max_input_bytes, MAX_PROMPT_BYTES)
    total = sum(len(message.content.encode("utf-8")) for message in messages)
    if total > limit:
        raise PromptInputTooLargeError("prompt_bytes", total, limit)
    return RenderedPrompt(tuple(messages), tuple(chunks), nonce, total, limit)


def dry_run(spec: SpecLike, values: dict[str, str], sources: list[PromptSource]) -> RenderedPrompt:
    """Stage-start sizing: identical to :func:`render_prompt` except for the fixed placeholder nonce."""
    return render_prompt(spec, values, sources, nonce=DRY_RUN_NONCE)


__all__ = ["CHUNK_CHARS", "DRY_RUN_NONCE", "PromptInputTooLargeError", "PromptRenderError", "PromptSource",
           "PromptSourceError", "PromptTemplateError", "PromptTooManyMessagesError", "RenderedMessage",
           "RenderedPrompt", "SourceChunk", "chunk_boundaries", "dry_run", "new_nonce", "render_prompt",
           "render_task"]
