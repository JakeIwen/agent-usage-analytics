"""Plain-text formatting for terminal reports."""
from __future__ import annotations

from typing import List, Sequence


def tokens(count: float) -> str:
    """1439000000 -> 1.44B, 359000 -> 359K"""
    for unit, size in (("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if abs(count) >= size:
            value = count / size
            digits = 2 if value < 10 else 1 if value < 100 else 0
            return f"{value:.{digits}f}{unit}"
    return f"{count:.0f}"


def percent(part: float, whole: float) -> str:
    return f"{100 * part / whole:.1f}%" if whole else "n/a"


def table(headers: Sequence[str], rows: Sequence[Sequence[object]]) -> str:
    """First column left-aligned, the rest right-aligned."""
    cells: List[List[str]] = [[str(cell) for cell in row] for row in rows]
    widths = [max([len(header)] + [len(row[index]) for row in cells]) for index, header in enumerate(headers)]

    def line(values: Sequence[str]) -> str:
        padded = [
            value.ljust(width) if index == 0 else value.rjust(width)
            for index, (value, width) in enumerate(zip(values, widths))
        ]
        return "  ".join(padded).rstrip()

    return "\n".join([line(headers), line(["-" * width for width in widths])] + [line(row) for row in cells])


def section(title: str, *blocks: str) -> str:
    return "\n".join([title, "=" * len(title), *blocks, ""])
