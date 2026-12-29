"""Split Markdown / plain text into overlapping chunks."""

from __future__ import annotations

# Rough token estimate: 1 token ≈ 4 chars. 500 tokens ≈ 2000 chars; 50 overlap ≈ 200.
_TARGET_CHARS = 2000
_OVERLAP_CHARS = 200
_MAX_CHUNKS = 1000


def split_text(text: str, *, target_chars: int = _TARGET_CHARS, overlap: int = _OVERLAP_CHARS) -> list[str]:
    cleaned = text.replace("\r\n", "\n").strip()
    if not cleaned:
        return []
    if target_chars <= 0:
        raise ValueError("target_chars must be positive")
    overlap = max(0, min(overlap, target_chars - 1))
    if len(cleaned) <= target_chars:
        return [cleaned]

    paragraphs = [p.strip() for p in cleaned.split("\n\n") if p.strip()]
    chunks: list[str] = []
    buf = ""
    for para in paragraphs or [cleaned]:
        candidate = f"{buf}\n\n{para}".strip() if buf else para
        if len(candidate) <= target_chars:
            buf = candidate
            continue
        if buf:
            chunks.append(buf)
            if len(chunks) >= _MAX_CHUNKS:
                return chunks[:_MAX_CHUNKS]
            overlap_text = buf[-overlap:] if overlap and len(buf) > overlap else ""
            buf = f"{overlap_text}\n\n{para}".strip() if overlap_text else para
        else:
            buf = para
        pieces = _split_oversized(buf, target_chars, overlap)
        for piece in pieces[:-1]:
            chunks.append(piece)
            if len(chunks) >= _MAX_CHUNKS:
                return chunks[:_MAX_CHUNKS]
        buf = pieces[-1] if pieces else ""
        if len(buf) > target_chars:
            # Last piece can still exceed target when overlap makes the window grow;
            # force a hard cut with no overlap on the remainder.
            hard = _split_oversized(buf, target_chars, 0)
            for piece in hard[:-1]:
                chunks.append(piece)
                if len(chunks) >= _MAX_CHUNKS:
                    return chunks[:_MAX_CHUNKS]
            buf = hard[-1] if hard else ""
    if buf and len(chunks) < _MAX_CHUNKS:
        pieces = _split_oversized(buf, target_chars, overlap)
        for piece in pieces:
            if len(chunks) >= _MAX_CHUNKS:
                break
            if len(piece) > target_chars:
                for hard in _split_oversized(piece, target_chars, 0):
                    if len(chunks) >= _MAX_CHUNKS:
                        break
                    chunks.append(hard)
            else:
                chunks.append(piece)
    return chunks[:_MAX_CHUNKS]


def _split_oversized(text: str, target_chars: int, overlap: int) -> list[str]:
    """Split text into pieces of at most target_chars, keeping overlap."""
    if not text:
        return []
    if len(text) <= target_chars:
        return [text]
    pieces: list[str] = []
    start = 0
    seen = 0
    while start < len(text):
        end = min(start + target_chars, len(text))
        pieces.append(text[start:end])
        if end >= len(text):
            break
        next_start = max(0, end - overlap) if overlap else end
        if next_start <= start:
            next_start = end
        start = next_start
        seen += 1
        if seen > len(text):
            break
    return pieces
