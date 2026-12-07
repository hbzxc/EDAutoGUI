from __future__ import annotations

from tkinter import ttk
from typing import Any


def _parse_cell(text: str, numeric: bool) -> tuple[int, Any]:
    """Return (empty_flag, value) so blanks/dashes sort after real values."""
    s = (text or '').strip()
    if not s or s in ('—', '-', '–', '?', 'N/A', 'n/a'):
        return (1, 0.0 if numeric else '')
    if numeric:
        cleaned = (
            s.replace(',', '')
            .replace('~', '')
            .replace('cr', '')
            .replace('CR', '')
            .replace('t', '')
            .strip()
        )
        try:
            return (0, float(cleaned))
        except ValueError:
            return (0, s.lower())
    return (0, s.lower())


class TreeColumnSorter:
    """Click Treeview column headings to sort; click again to reverse."""

    def __init__(
        self,
        tree: ttk.Treeview,
        *,
        titles: dict[str, str] | None = None,
        numeric_columns: set[str] | frozenset[str] | None = None,
    ):
        self.tree = tree
        self.cols = list(tree['columns'])
        self.titles = {
            c: (titles or {}).get(c) or (tree.heading(c, 'text') or c) for c in self.cols
        }
        self.numeric = set(numeric_columns or ())
        self._col: str | None = None
        self._reverse = False
        for c in self.cols:
            self.tree.heading(c, text=self.titles[c], command=lambda col=c: self.sort_by(col))

    def reset_indicators(self) -> None:
        """Restore plain heading titles (e.g. after reloading rows)."""
        self._col = None
        self._reverse = False
        for c in self.cols:
            self.tree.heading(c, text=self.titles[c])

    def sort_by(self, col: str) -> None:
        if col not in self.cols:
            return
        if self._col == col:
            self._reverse = not self._reverse
        else:
            self._col = col
            self._reverse = False

        is_num = col in self.numeric
        rows = [
            (_parse_cell(self.tree.set(iid, col), is_num), iid)
            for iid in self.tree.get_children('')
        ]
        rows.sort(key=lambda t: t[0], reverse=self._reverse)
        for idx, (_val, iid) in enumerate(rows):
            self.tree.move(iid, '', idx)

        arrow = '▼' if self._reverse else '▲'
        for c in self.cols:
            base = self.titles[c]
            self.tree.heading(c, text=f'{base} {arrow}' if c == col else base)
