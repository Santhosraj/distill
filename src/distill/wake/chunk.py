"""Chunking: split a document into buffer-sized slices along its natural seams.

Paragraphs are packed together up to the size budget. A paragraph larger than the budget is
split at sentence boundaries, and a sentence larger than that is cut hard with an overlap so
no passage is lost at a seam. Each chunk carries the nearest preceding Markdown heading, so
a chunk from the middle of a long document still says what it is about.
"""

from __future__ import annotations

import re

_PARA = re.compile(r"\n\s*\n")
_SENT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[])")
_HEADING = re.compile(r"^#{1,6}\s+(.+)$", re.M)
_NBSP = chr(0xA0)


def normalize_whitespace(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", "    ")
    text = "\n".join(line.rstrip(" " + _NBSP) for line in text.split("\n"))
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _pieces(paragraph: str, size: int, overlap: int) -> list[str]:
    if len(paragraph) <= size:
        return [paragraph]
    out: list[str] = []
    buf = ""
    for sent in _SENT.split(paragraph):
        if len(sent) > size:
            if buf:
                out.append(buf)
                buf = ""
            step = max(1, size - overlap)
            out.extend(sent[i : i + size] for i in range(0, len(sent), step))
            continue
        if buf and len(buf) + 1 + len(sent) > size:
            out.append(buf)
            buf = sent
        else:
            buf = f"{buf} {sent}" if buf else sent
    if buf:
        out.append(buf)
    return out


def chunk_text(text: str, size: int = 1200, overlap: int = 150) -> list[str]:
    text = normalize_whitespace(text)
    if not text:
        return []
    chunks: list[str] = []
    buf = ""
    heading: str | None = None
    buf_heading: str | None = None

    def flush() -> None:
        nonlocal buf
        if buf.strip():
            prefix = ""
            if buf_heading and not buf.lstrip().startswith("#"):
                prefix = f"[section: {buf_heading}]\n"
            chunks.append(prefix + buf.strip())
        buf = ""

    for para in _PARA.split(text):
        para = para.strip()
        if not para:
            continue
        m = _HEADING.match(para)
        if m:
            heading = m.group(1).strip()
        for piece in _pieces(para, size, overlap):
            if buf and len(buf) + 2 + len(piece) > size:
                flush()
            if not buf:
                buf_heading = heading
            buf = f"{buf}\n\n{piece}" if buf else piece
    flush()
    return chunks
