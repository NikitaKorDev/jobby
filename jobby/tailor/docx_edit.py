"""Formatting-preserving edits on a python-docx Document.

Only body paragraphs are addressed (``doc.paragraphs``); tables, headers,
footers and styles are never modified. Two operations exist:

* rewrite: replace a paragraph's text. Leading runs whose text is kept
  verbatim (for example a bold "Languages:" label) stay as they are; the
  remaining text goes into the next run, keeping that run's formatting, and
  the runs after it are emptied. A rewrite that would merge runs with
  different formatting is refused.
* reorder: permute the paragraphs of one bullet block (consecutive list
  paragraphs with the same numbering and level).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from docx.document import Document as DocumentType
from docx.text.paragraph import Paragraph
from lxml import etree

MIN_EDITABLE_WORDS = 4


@dataclass(frozen=True)
class ParaInfo:
    index: int
    text: str
    kind: str  # "heading" | "bullet" | "text" | "empty"
    block: int | None  # bullet block id (first paragraph index of the block)
    editable: bool  # may be rewritten


def _numbering_key(paragraph: Paragraph) -> tuple | None:
    p_pr = paragraph._p.pPr
    if p_pr is not None and p_pr.numPr is not None:
        num_id = p_pr.numPr.numId.val if p_pr.numPr.numId is not None else None
        if num_id in (None, 0):  # numId 0 explicitly removes numbering
            return None
        ilvl = p_pr.numPr.ilvl.val if p_pr.numPr.ilvl is not None else 0
        return ("num", num_id, ilvl)
    style = paragraph.style.name if paragraph.style is not None else ""
    if style.lower().startswith("list"):
        return ("style", style)
    return None


def _is_heading(paragraph: Paragraph) -> bool:
    style = (paragraph.style.name if paragraph.style is not None else "").lower()
    return style.startswith("heading") or style == "title" or style == "subtitle"


def _runs_cover_text(paragraph: Paragraph) -> bool:
    """False when text lives outside direct runs (hyperlinks, fields, ...)."""
    return "".join(run.text for run in paragraph.runs) == paragraph.text


def describe(doc: DocumentType) -> list[ParaInfo]:
    paragraphs = list(doc.paragraphs)
    infos: list[ParaInfo] = []
    block_id: int | None = None
    prev_key: tuple | None = None
    prev_el = None
    for index, paragraph in enumerate(paragraphs):
        text = paragraph.text.strip()
        key = _numbering_key(paragraph) if text else None
        adjacent = prev_el is not None and paragraph._p.getprevious() is prev_el
        if key is not None:
            if not (adjacent and key == prev_key and block_id is not None):
                block_id = index
        else:
            block_id = None
        if not text:
            kind = "empty"
        elif _is_heading(paragraph):
            kind = "heading"
        elif key is not None:
            kind = "bullet"
        else:
            kind = "text"
        editable = (
            kind in ("bullet", "text")
            and len(text.split()) >= MIN_EDITABLE_WORDS
            and _runs_cover_text(paragraph)
        )
        infos.append(
            ParaInfo(
                index=index,
                text=text,
                kind=kind,
                block=block_id if key is not None else None,
                editable=editable,
            )
        )
        prev_key = key
        prev_el = paragraph._p
    return infos


def bullet_blocks(infos: Sequence[ParaInfo]) -> dict[int, list[int]]:
    blocks: dict[int, list[int]] = {}
    for info in infos:
        if info.block is not None:
            blocks.setdefault(info.block, []).append(info.index)
    return {key: value for key, value in blocks.items() if len(value) > 1}


def _rpr_key(run) -> bytes:
    rpr = run._r.rPr
    return etree.tostring(rpr) if rpr is not None else b""


def rewrite_paragraph(paragraph: Paragraph, new_text: str) -> str | None:
    """Replace the paragraph's text in place. Returns a refusal reason or None."""
    new_text = " ".join(new_text.split())
    runs = list(paragraph.runs)
    if not runs:
        return "paragraph has no text runs"
    if not _runs_cover_text(paragraph):
        return "paragraph contains hyperlinks or fields"

    # Keep leading runs that the new text repeats verbatim (labels like "Skills:").
    kept = 0
    prefix = ""
    while kept < len(runs) - 1:
        piece = runs[kept].text
        if piece and new_text.startswith(prefix + piece):
            prefix += piece
            kept += 1
        else:
            break
    remainder = new_text[len(prefix):]
    rest = [run for run in runs[kept:]]
    with_text = [run for run in rest if run.text]
    if len({_rpr_key(run) for run in with_text}) > 1:
        return "would merge runs with different formatting"
    target = with_text[0] if with_text else rest[0]
    target.text = remainder
    for run in rest:
        if run is not target:
            run.text = ""
    return None


def reorder_block(paragraphs: Sequence[Paragraph], current: Sequence[int], new_order: Sequence[int]) -> None:
    """Move the block's paragraph elements into ``new_order`` (same index set)."""
    elements = {index: paragraphs[index]._p for index in current}
    first = elements[current[0]]
    parent = first.getparent()
    position = parent.index(first)
    for index in current:
        parent.remove(elements[index])
    for offset, index in enumerate(new_order):
        parent.insert(position + offset, elements[index])
