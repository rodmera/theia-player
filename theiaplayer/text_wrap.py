"""Cell-aware styled text wrapping and truncation helpers for Rich/Textual options."""

from __future__ import annotations

from collections.abc import Sequence

from rich.cells import cell_len
from rich.text import Text


def truncate_cells(text: str, max_cells: int, ellipsis: str = "…") -> str:
    """Truncate *text* so its terminal display width is at most *max_cells*."""
    if max_cells <= 0:
        return ""
    if cell_len(text) <= max_cells:
        return text
    ell_w = cell_len(ellipsis)
    if max_cells <= ell_w:
        return ellipsis if ell_w == max_cells else ""
    budget = max_cells - ell_w
    out: list[str] = []
    used = 0
    for ch in text:
        w = cell_len(ch)
        if used + w > budget:
            break
        out.append(ch)
        used += w
    return "".join(out).rstrip() + ellipsis


def wrap_styled_text(
    prefix: tuple[str, str],
    segments: Sequence[tuple[str, str]],
    width: int,
    *,
    indent: str | None = None,
) -> Text:
    """Wrap styled *segments* after *prefix* to fit within *width* terminal cells.

    Returns a single ``Rich.Text`` with explicit ``\\n`` breaks and hanging
    continuation indentation so Textual ``OptionList`` renders the item across
    multiple lines inside the same ``Option`` without ellipsis truncation.
    When the full content already fits on one line, it is returned unwrapped.
    """
    prefix_text, prefix_style = prefix
    prefix_cells = cell_len(prefix_text)
    cont_indent = (" " * prefix_cells) if indent is None else indent
    cont_cells = cell_len(cont_indent)
    max_width = max(prefix_cells + 4, cont_cells + 4, int(width))

    body = Text()
    for seg_text, seg_style in segments:
        if seg_text:
            clean = seg_text.replace("\r\n", " ").replace("\r", " ").replace("\n", " ").replace("\t", " ")
            body.append(clean, style=seg_style)

    plain = body.plain
    if not plain.strip():
        out = Text()
        if prefix_text:
            out.append(prefix_text, style=prefix_style)
        return out

    if prefix_cells + cell_len(plain) <= max_width:
        out = Text()
        if prefix_text:
            out.append(prefix_text, style=prefix_style)
        out.append_text(body)
        return out

    slices: list[tuple[int, int]] = []
    n = len(plain)
    pos = 0

    while pos < n:
        if slices:
            while pos < n and plain[pos] == " ":
                pos += 1
            if pos >= n:
                break
        budget = max_width - (prefix_cells if not slices else cont_cells)
        if cell_len(plain[pos:]) <= budget:
            if plain[pos:].strip():
                slices.append((pos, n))
            break

        used = 0
        end = pos
        last_space = -1
        while end < n:
            ch = plain[end]
            w = cell_len(ch)
            if used + w > budget:
                break
            if ch == " ":
                last_space = end
            used += w
            end += 1

        if end < n and plain[end] == " ":
            slice_end = end
            while slice_end > pos and plain[slice_end - 1] == " ":
                slice_end -= 1
            if slice_end > pos:
                slices.append((pos, slice_end))
            pos = end + 1
        elif last_space > pos and plain[pos:last_space].strip():
            slice_end = last_space
            while slice_end > pos and plain[slice_end - 1] == " ":
                slice_end -= 1
            slices.append((pos, slice_end))
            pos = last_space + 1
        else:
            if end == pos:
                end = pos + 1
            slices.append((pos, end))
            pos = end

    out = Text()
    if not slices:
        if prefix_text:
            out.append(prefix_text, style=prefix_style)
        return out
    for i, (start, end) in enumerate(slices):
        if i == 0:
            if prefix_text:
                out.append(prefix_text, style=prefix_style)
        else:
            out.append("\n")
            if cont_indent:
                out.append(cont_indent)
        out.append_text(body[start:end])
    return out
