"""Library-wide splitting of cached content. Sizes use ~4 characters/token."""
from __future__ import annotations

import math
import re
from bisect import bisect_right

from app.providers.embeddings.base import EmbeddingClient
from app.schema import ChunkingSettings, DocumentError, ParsedDocument


def _sentences(text: str) -> list[tuple[int, int]]:
    boundaries = [0, *[m.end() for m in re.finditer(r'[.!?]["\u201d\u2019\']?\s+|\n\n+', text)], len(text)]
    return [(a, b) for a, b in zip(boundaries, boundaries[1:]) if text[a:b].strip()]


def _windows(text: str, size: int, overlap: int, boundaries: list[int] | None = None, preferred: list[list[int]] | None = None, minimum_fraction: float = 0.0, limit: int | None = None, split_final: bool = False) -> list[tuple[int, int]]:
    result = []
    start = 0
    while start < len(text):
        end = min(len(text), start + size)
        if end < len(text) or split_final:
            for choices in preferred or ([boundaries] if boundaries else []):
                # Semantic windows stop at the first accepted topic change;
                # packing strategies prefer the last boundary that fits.
                i = bisect_right(choices, start + overlap) if split_final else bisect_right(choices, end) - 1
                if 0 <= i < len(choices) and start + overlap < choices[i] <= end and choices[i] > start + size * minimum_fraction:
                    end = choices[i]
                    break
        result.append((start, end))
        if limit is not None and len(result) >= limit:
            break
        if end == len(text):
            break
        start = max(start + 1, end - overlap)
    return result


def _distance(left: list[float], right: list[float]) -> float:
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    norm = math.sqrt(sum(v * v for v in left) * sum(v * v for v in right))
    return 1.0 - dot / norm if norm else 0.0


async def chunk_parsed(parsed: ParsedDocument, config: ChunkingSettings, *, document_id: str,
                       embeddings: EmbeddingClient, max_chunks: int) -> ParsedDocument:
    blocks = parsed.blocks or parsed.chunks
    text_blocks = [b for b in blocks if b.kind != "figure" and b.text.strip()]
    pieces = []
    starts = []
    cursor = 0
    for block in text_blocks:
        starts.append(cursor)
        value = block.text.strip() + "\n\n"
        pieces.append(value)
        cursor += len(value)
    text = "".join(pieces).rstrip()
    size, overlap = config.chunk_size * 4, config.chunk_overlap * 4
    boundaries = None
    preferred = None
    if config.strategy == "paragraph":
        boundaries = [m.end() for m in re.finditer(r"\n\n+", text)]
    elif config.strategy == "sentence":
        boundaries = [end for _, end in _sentences(text)]
    elif config.strategy == "recursive":
        # Prefer paragraph breaks; smaller windows use line/sentence/word breaks.
        preferred = [[m.end() for m in re.finditer(pattern, text)] for pattern in (r"\n\n+", r"\n", r"[.!?]\s+", r"\s+")]
    elif config.strategy == "semantic" and text:
        # Group sentences into bounded neighborhoods; this avoids a request per
        # tiny sentence and still compares adjacent meaning rather than lengths.
        units = _windows(text, max(256, size // 2), 0, [end for _, end in _sentences(text)])
        distances = []
        previous = None
        for start in range(0, len(units), 16):
            batch = [text[a:b] for a, b in units[start:start + 16]]
            vectors = await embeddings.embed_texts(batch)
            if len(vectors) != len(batch):
                raise DocumentError("index_failed")
            for vector in vectors:
                if previous is not None:
                    distances.append(_distance(previous, vector))
                previous = vector
        # The largest adjacent changes (top 10%) define semantic breaks.
        sorted_distances = sorted(distances)
        threshold = sorted_distances[min(len(distances) - 1, int(len(distances) * 0.9))] if distances else 1.0
        boundaries = [units[i][1] for i, distance in enumerate(distances) if distance > 1e-6 and distance >= threshold]
    windows = _windows(text, size, overlap, boundaries, preferred, 0.0 if config.strategy == "semantic" else 1 / 3, limit=max_chunks + 1, split_final=config.strategy == "semantic") if text else []
    chunks = []
    for start, end in windows[:max_chunks]:
        block = text_blocks[max(0, bisect_right(starts, start) - 1)]
        content = text[start:end].strip()
        if content:
            chunks.append(block.model_copy(update={"chunk_id": f"{document_id}:{len(chunks):04d}",
                "ordinal": len(chunks), "text": content, "kind": "table" if block.kind == "table" else "text",
                "token_count": math.ceil(len(content) / 4)}))
    figures = [b for b in blocks if b.kind == "figure"]
    remaining = max_chunks - len(chunks)
    for block in figures[:remaining]:
        chunks.append(block.model_copy(update={"chunk_id": f"{document_id}:{len(chunks):04d}", "ordinal": len(chunks)}))
    if not chunks:
        raise DocumentError("empty_document")
    truncated = len(windows) + len(figures) > max_chunks
    indexed_pages = max((chunk.page or 0 for chunk in chunks), default=0)
    if not truncated:
        # A large chunk can span several pages while its citation starts on
        # the first one. Full coverage retains the parser's page count.
        indexed_pages = parsed.indexed_page_count or indexed_pages
    return parsed.model_copy(update={"chunks": chunks, "truncated": parsed.truncated or truncated,
        "truncation_reason": parsed.truncation_reason or ("chunk_limit" if truncated else None),
        "indexed_page_count": indexed_pages or parsed.indexed_page_count})
