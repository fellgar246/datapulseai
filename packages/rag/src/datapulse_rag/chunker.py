"""Section-aware Markdown chunker preserving heading hierarchy and metadata."""

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

__all__ = ["DocType", "DocumentChunk", "chunk_markdown", "content_sha256"]

DocType = Literal["runbook", "contract", "dbt_doc", "postmortem"]

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")


def content_sha256(text: str) -> str:
    """Return a deterministic SHA-256 hex digest for canonical UTF-8 text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class DocumentChunk:
    """One indexed Markdown section (or sub-chunk) with its structural metadata."""

    position: int
    title: str
    heading_path: tuple[str, ...]
    doc_type: DocType
    published_at: datetime | None
    content: str
    content_hash: str


def chunk_markdown(
    markdown: str,
    *,
    title: str | None = None,
    doc_type: DocType = "runbook",
    published_at: datetime | None = None,
    max_chars: int = 1600,
    overlap_chars: int = 160,
) -> list[DocumentChunk]:
    """Split Markdown by heading sections while respecting fenced code blocks.

    Each resulting `DocumentChunk` retains the document `title`, hierarchical
    `heading_path`, `doc_type`, `published_at`, `position`, and a deterministic
    `content_hash`. Sections longer than `max_chars` are split on paragraph
    boundaries with optional `overlap_chars`.
    """
    if max_chars <= 0:
        raise ValueError("max_chars must be positive")
    if overlap_chars < 0 or overlap_chars >= max_chars:
        raise ValueError("overlap_chars must be >= 0 and < max_chars")

    normalized = markdown.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        return []

    sections = _split_sections(normalized)
    resolved_title = title or _infer_title(sections) or "Untitled"

    chunks: list[DocumentChunk] = []
    position = 0
    for heading_path, section_text in sections:
        for piece in _split_long_section(section_text, max_chars=max_chars, overlap=overlap_chars):
            digest = content_sha256(f"{' > '.join(heading_path)}\n{piece}")
            chunks.append(
                DocumentChunk(
                    position=position,
                    title=resolved_title,
                    heading_path=heading_path,
                    doc_type=doc_type,
                    published_at=published_at,
                    content=piece,
                    content_hash=digest,
                )
            )
            position += 1
    return chunks


def _split_sections(markdown: str) -> list[tuple[tuple[str, ...], str]]:
    """Group lines into `(heading_path, text)` sections, ignoring headings inside code fences."""
    sections: list[tuple[tuple[str, ...], str]] = []
    heading_stack: list[tuple[int, str]] = []
    current_lines: list[str] = []
    current_path: tuple[str, ...] = ()
    active_fence: str | None = None

    def flush() -> None:
        body = "\n".join(current_lines).strip()
        if body:
            sections.append((current_path, body))

    for line in markdown.split("\n"):
        fence_match = _FENCE_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)[0]
            if active_fence is None:
                active_fence = marker
            elif active_fence == marker:
                active_fence = None
            current_lines.append(line)
            continue

        if active_fence is None:
            heading_match = _HEADING_RE.match(line)
            if heading_match:
                flush()
                level = len(heading_match.group(1))
                heading_text = heading_match.group(2).strip()
                while heading_stack and heading_stack[-1][0] >= level:
                    heading_stack.pop()
                heading_stack.append((level, heading_text))
                current_path = tuple(text for _, text in heading_stack)
                current_lines = [line]
                continue

        current_lines.append(line)

    flush()
    return sections


def _infer_title(sections: list[tuple[tuple[str, ...], str]]) -> str | None:
    for heading_path, _ in sections:
        if heading_path:
            return heading_path[0]
    return None


def _split_long_section(text: str, *, max_chars: int, overlap: int) -> list[str]:
    if len(text) <= max_chars:
        return [text]

    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    pieces: list[str] = []
    current = ""

    for para in paragraphs:
        if len(para) > max_chars:
            if current:
                pieces.append(current)
                current = ""
            start = 0
            while start < len(para):
                end = min(start + max_chars, len(para))
                pieces.append(para[start:end].strip())
                if end == len(para):
                    break
                start = max(start + 1, end - overlap)
            continue

        candidate = f"{current}\n\n{para}" if current else para
        if len(candidate) <= max_chars:
            current = candidate
        else:
            if current:
                pieces.append(current)
                tail = current[-overlap:].strip() if overlap > 0 else ""
                candidate_with_overlap = f"{tail}\n\n{para}" if tail else para
                current = (
                    candidate_with_overlap if len(candidate_with_overlap) <= max_chars else para
                )
            else:
                current = para

    if current:
        pieces.append(current)
    return [piece for piece in pieces if piece]
