"""Chunking strutturale Markdown, compattazione breadcrumb e deduplica overlap."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from rag_it.security import sanitize_document_content

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^([`~]{3,})(.*)$")
_LIST_ITEM_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")


class _ChunkLike(Protocol):
    source_file: str
    section: str
    chunk_index: int
    text: str


@dataclass(frozen=True)
class _MarkdownBlock:
    """Blocco atomico estratto da un documento Markdown."""

    kind: str
    text: str


@dataclass(frozen=True)
class _MarkdownSection:
    """Sezione logica associata a una gerarchia di intestazioni Markdown."""

    section_path: str
    parent_group: str
    leaf_title: str
    level: int
    blocks: list[_MarkdownBlock]


def _split_oversized_code_block(block_text: str, max_chars: int) -> list[str]:
    """Divide un blocco di codice molto lungo su confini di riga preservando i fence."""
    lines = block_text.splitlines()
    if len(lines) <= 2 or len(block_text) <= max_chars:
        return [block_text]

    opening = lines[0]
    closing = lines[-1] if _FENCE_RE.match(lines[-1].strip()) else "```"
    body_lines = lines[1:-1] if closing == lines[-1] else lines[1:]

    parts: list[str] = []
    current_lines: list[str] = []
    budget = max(200, max_chars - len(opening) - len(closing) - 4)
    current_len = 0

    for line in body_lines:
        line_cost = len(line) + 1
        if current_lines and current_len + line_cost > budget:
            parts.append("\n".join([opening, *current_lines, closing]))
            current_lines = [line]
            current_len = line_cost
        else:
            current_lines.append(line)
            current_len += line_cost

    if current_lines:
        parts.append("\n".join([opening, *current_lines, closing]))
    return parts


def _split_oversized_text_block(block_text: str, max_chars: int) -> list[str]:
    """Divide un singolo blocco testuale lungo su confini di riga o parola."""
    if len(block_text) <= max_chars:
        return [block_text]

    lines = block_text.splitlines()
    if len(lines) > 1:
        parts: list[str] = []
        acc: list[str] = []
        acc_len = 0
        for line in lines:
            cost = len(line) + 1
            if acc and acc_len + cost > max_chars:
                parts.append("\n".join(acc).strip())
                acc = [line]
                acc_len = cost
            else:
                acc.append(line)
                acc_len += cost
        if acc:
            parts.append("\n".join(acc).strip())
        if all(len(p) <= max_chars * 1.25 for p in parts):
            return [p for p in parts if p]

    words = block_text.split()
    parts = []
    current: list[str] = []
    current_len = 0
    for word in words:
        cost = len(word) + (1 if current else 0)
        if current and current_len + cost > max_chars:
            parts.append(" ".join(current))
            current = [word]
            current_len = len(word)
        else:
            current.append(word)
            current_len += cost
    if current:
        parts.append(" ".join(current))
    return parts


def _parse_markdown_sections(content: str, fallback_title: str) -> list[_MarkdownSection]:
    """Analizza il Markdown in sezioni e blocchi rispettando fence, elenchi e tabelle."""
    lines = content.splitlines()
    heading_stack: dict[int, str] = {}
    sections: list[_MarkdownSection] = []
    current_blocks: list[_MarkdownBlock] = []
    current_section_path = fallback_title
    current_parent_group = fallback_title
    current_leaf_title = fallback_title
    current_level = 1

    def flush_section() -> None:
        nonlocal current_blocks
        if current_blocks:
            sections.append(
                _MarkdownSection(
                    section_path=current_section_path,
                    parent_group=current_parent_group,
                    leaf_title=current_leaf_title,
                    level=current_level,
                    blocks=current_blocks,
                )
            )
            current_blocks = []

    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        heading_match = _HEADING_RE.match(line)
        if heading_match:
            flush_section()
            level = len(heading_match.group(1))
            title = heading_match.group(2).strip()
            heading_stack[level] = title
            for deeper in [lvl for lvl in heading_stack if lvl > level]:
                del heading_stack[deeper]
            ordered_titles = [heading_stack[lvl] for lvl in sorted(heading_stack)]
            current_section_path = " > ".join(ordered_titles) or fallback_title
            parent_titles = [heading_stack[lvl] for lvl in sorted(heading_stack) if lvl <= 2]
            current_parent_group = " > ".join(parent_titles) or current_section_path
            current_leaf_title = title
            current_level = level
            i += 1
            continue

        fence_match = _FENCE_RE.match(stripped)
        if fence_match:
            fence_marker = fence_match.group(1)
            fence_char = fence_marker[0]
            fence_len = len(fence_marker)
            code_lines = [line]
            i += 1
            while i < n:
                code_lines.append(lines[i])
                candidate = lines[i].strip()
                if (
                    candidate.startswith(fence_char * fence_len)
                    and candidate == fence_char * len(candidate)
                ):
                    i += 1
                    break
                i += 1
            current_blocks.append(
                _MarkdownBlock(kind="code", text="\n".join(code_lines).rstrip())
            )
            continue

        if re.match(r"^(?:[-*_]\s*){3,}$", stripped):
            i += 1
            continue

        if _LIST_ITEM_RE.match(line):
            item_lines = [line]
            i += 1
            in_nested_fence = False
            nested_char = ""
            nested_len = 0

            while i < n:
                nxt = lines[i]
                nxt_stripped = nxt.strip()

                if in_nested_fence:
                    item_lines.append(nxt)
                    if (
                        nxt_stripped.startswith(nested_char * nested_len)
                        and nxt_stripped == nested_char * len(nxt_stripped)
                    ):
                        in_nested_fence = False
                    i += 1
                    continue

                if not nxt_stripped:
                    if i + 1 < n and (
                        lines[i + 1].startswith("  ") or lines[i + 1].startswith("\t")
                    ):
                        item_lines.append(nxt)
                        i += 1
                        continue
                    break

                if _HEADING_RE.match(nxt):
                    break

                if _LIST_ITEM_RE.match(nxt) and not nxt.startswith((" ", "\t")):
                    break

                if nxt.startswith((" ", "\t")):
                    item_lines.append(nxt)
                    nested_fence = _FENCE_RE.match(nxt_stripped)
                    if nested_fence:
                        in_nested_fence = True
                        nested_char = nested_fence.group(1)[0]
                        nested_len = len(nested_fence.group(1))
                    i += 1
                    continue

                if (
                    _FENCE_RE.match(nxt_stripped)
                    or nxt_stripped.startswith((">", "|"))
                ):
                    break
                item_lines.append(nxt)
                i += 1

            current_blocks.append(
                _MarkdownBlock(kind="list_item", text="\n".join(item_lines).rstrip())
            )
            continue

        if stripped.startswith(">"):
            quote_lines = [line]
            i += 1
            while i < n and lines[i].strip().startswith(">"):
                quote_lines.append(lines[i])
                i += 1
            current_blocks.append(
                _MarkdownBlock(kind="quote", text="\n".join(quote_lines).rstrip())
            )
            continue

        if stripped.startswith("|"):
            table_lines = [line]
            i += 1
            while i < n and lines[i].strip().startswith("|"):
                table_lines.append(lines[i])
                i += 1
            current_blocks.append(
                _MarkdownBlock(kind="table", text="\n".join(table_lines).rstrip())
            )
            continue

        para_lines = [line]
        i += 1
        while i < n:
            nxt = lines[i]
            nxt_stripped = nxt.strip()
            if (
                not nxt_stripped
                or _HEADING_RE.match(nxt)
                or _FENCE_RE.match(nxt_stripped)
                or _LIST_ITEM_RE.match(nxt)
                or nxt_stripped.startswith((">", "|"))
            ):
                break
            para_lines.append(nxt)
            i += 1
        current_blocks.append(
            _MarkdownBlock(kind="paragraph", text="\n".join(para_lines).rstrip())
        )

    flush_section()
    return sections


def _extract_overlap_blocks(
    blocks: list[_MarkdownBlock], overlap_chars: int
) -> list[_MarkdownBlock]:
    """Seleziona i blocchi finali di un chunk come overlap controllato."""
    if overlap_chars <= 0 or not blocks:
        return []

    selected: list[_MarkdownBlock] = []
    acc_chars = 0
    for block in reversed(blocks):
        if block.kind == "code" and selected:
            break
        if len(block.text) <= overlap_chars and acc_chars + len(block.text) <= overlap_chars + 40:
            selected.insert(0, block)
            acc_chars += len(block.text)
            if acc_chars >= overlap_chars:
                break
        elif not selected and block.kind != "code":
            tail = block.text[-overlap_chars:]
            first_space = tail.find(" ")
            if first_space != -1 and len(tail) > first_space + 1:
                tail = tail[first_space + 1 :]
            if tail.strip():
                selected.insert(0, _MarkdownBlock(kind=block.kind, text=tail.strip()))
            break
        else:
            break

    return selected


def _coalesce_small_subsections(
    sections: list[_MarkdownSection], max_chars: int
) -> list[_MarkdownSection]:
    """Accorpa sotto-sezioni consecutive (###) sotto lo stesso padre (##) se stanno in max_chars."""
    if not sections:
        return []

    merged: list[_MarkdownSection] = []
    for sec in sections:
        sec_len = sum(len(b.text) for b in sec.blocks) + 2 * max(0, len(sec.blocks) - 1)
        if merged and sec.level >= 3 and merged[-1].parent_group == sec.parent_group:
            prev = merged[-1]
            prev_len = sum(len(b.text) for b in prev.blocks) + 2 * max(0, len(prev.blocks) - 1)
            heading_block = _MarkdownBlock(kind="paragraph", text=f"### {sec.leaf_title}")
            combined_len = prev_len + 2 + len(heading_block.text) + 2 + sec_len
            if combined_len <= max_chars:
                merged[-1] = _MarkdownSection(
                    section_path=prev.section_path,
                    parent_group=prev.parent_group,
                    leaf_title=prev.leaf_title,
                    level=prev.level,
                    blocks=[*prev.blocks, heading_block, *sec.blocks],
                )
                continue
        merged.append(sec)
    return merged


def chunk_markdown_document(
    content: str,
    source_file: str,
    max_chars: int = 950,
    overlap_chars: int = 90,
) -> list[dict[str, Any]]:
    """Sanitizza e segmenta un documento Markdown in chunk coerenti con metadati completi."""
    sanitized_content, _ = sanitize_document_content(content, source_file=source_file)
    fallback_title = Path(source_file).stem
    raw_sections = _parse_markdown_sections(sanitized_content, fallback_title=fallback_title)
    sections = _coalesce_small_subsections(raw_sections, max_chars=max_chars)

    raw_chunks: list[tuple[str, str]] = []
    for section in sections:
        normalized_blocks: list[_MarkdownBlock] = []
        for block in section.blocks:
            if len(block.text) <= max_chars:
                normalized_blocks.append(block)
            elif block.kind == "code":
                for piece in _split_oversized_code_block(block.text, max_chars):
                    normalized_blocks.append(_MarkdownBlock(kind="code", text=piece))
            else:
                for piece in _split_oversized_text_block(block.text, max_chars):
                    normalized_blocks.append(_MarkdownBlock(kind=block.kind, text=piece))

        current_group: list[_MarkdownBlock] = []
        current_len = 0

        for block in normalized_blocks:
            separator = 2 if current_group else 0
            block_len = len(block.text)
            if current_group and current_len + separator + block_len > max_chars:
                chunk_text = "\n\n".join(b.text for b in current_group).strip()
                if chunk_text:
                    raw_chunks.append((section.section_path, chunk_text))

                overlap_blocks = _extract_overlap_blocks(current_group, overlap_chars)
                if overlap_blocks and (
                    sum(len(b.text) for b in overlap_blocks) + block_len + 2 <= max_chars
                ):
                    current_group = [*overlap_blocks, block]
                else:
                    current_group = [block]
                current_len = sum(len(b.text) for b in current_group) + 2 * max(
                    0, len(current_group) - 1
                )
            else:
                current_group.append(block)
                current_len += separator + block_len

        if current_group:
            chunk_text = "\n\n".join(b.text for b in current_group).strip()
            if chunk_text:
                raw_chunks.append((section.section_path, chunk_text))

    chunks: list[dict[str, Any]] = []
    for idx, (section_path, body) in enumerate(raw_chunks):
        normalized_body = re.sub(r"\n{3,}", "\n\n", body).strip()
        chunks.append(
            {
                "chunk_id": f"{source_file}::chunk_{idx:03d}",
                "source_file": source_file,
                "section": section_path,
                "chunk_index": idx,
                "text": normalized_body,
            }
        )
    return chunks


def compact_section_label(section: str) -> str:
    """Rimuove il prefisso ridondante H1 mantenendo parent + sezione foglia per risparmiare token."""
    parts = [part.strip() for part in section.split(" > ") if part.strip()]
    if len(parts) <= 1:
        return section.strip()
    if len(parts) == 2:
        return parts[1]
    return " > ".join(parts[-2:])


def _deduplicate_overlap(first_text: str, second_text: str) -> str | None:
    """Se l'inizio di `second_text` ripete la fine di `first_text`, li unisce una volta sola."""
    max_probe = min(len(first_text), len(second_text), 240)
    for size in range(max_probe, 24, -1):
        suffix = first_text[-size:]
        if second_text.startswith(suffix):
            remainder = second_text[size:].lstrip("\n")
            if not remainder:
                return first_text
            return f"{first_text}\n\n{remainder}"
    return None


def merge_adjacent_chunks(chunks: list[_ChunkLike]) -> list[tuple[str, str, str]]:
    """Fonde chunk consecutivi dello stesso file/sezione rimuovendo l'overlap duplicato."""
    if not chunks:
        return []

    ordered = sorted(chunks, key=lambda c: (c.source_file, c.chunk_index))
    merged: list[tuple[str, str, str]] = []

    for chunk in ordered:
        if merged:
            prev_file, prev_sec, prev_text = merged[-1]
            if prev_file == chunk.source_file and prev_sec == chunk.section:
                overlap_removed = _deduplicate_overlap(prev_text, chunk.text)
                if overlap_removed is not None:
                    merged[-1] = (prev_file, prev_sec, overlap_removed)
                    continue
        merged.append((chunk.source_file, chunk.section, chunk.text))

    return merged
