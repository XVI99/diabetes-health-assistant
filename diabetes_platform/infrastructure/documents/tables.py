"""Preserve table HTML, spans, units and original strings. Never invent numbers."""

import re
from html.parser import HTMLParser
from itertools import pairwise

from diabetes_platform.core.errors import AppError


class TableHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows, self.cells, self.cell, self.text = [], [], None, []
        self.depth, self.suppressed = 0, 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.suppressed += 1
        if tag == "table":
            self.depth += 1
            if self.depth > 1:
                raise AppError("嵌套表格需人工复核", 422)
        if tag == "tr":
            self.cells = []
        elif tag in {"td", "th"}:
            if self.cell is not None:
                raise AppError("表格单元格标签未闭合", 422)
            attributes = dict(attrs)
            try:
                rowspan = int(attributes.get("rowspan", "1"))
                colspan = int(attributes.get("colspan", "1"))
            except (TypeError, ValueError):
                raise AppError("表格合并单元格参数异常", 422) from None
            if not 1 <= rowspan <= 200 or not 1 <= colspan <= 100:
                raise AppError("表格合并范围超限", 422)
            self.cell = {"rowspan": rowspan, "colspan": colspan, "header": tag == "th"}
            self.text = []
        elif tag == "br" and self.cell is not None:
            self.text.append("\n")

    def handle_data(self, data):
        if self.cell is not None and not self.suppressed:
            self.text.append(data)

    def handle_endtag(self, tag):
        if tag in {"script", "style"}:
            self.suppressed = max(0, self.suppressed - 1)
        if tag in {"td", "th"} and self.cell is not None:
            self.cells.append({**self.cell, "text": "".join(self.text).strip()})
            self.cell = None
        elif tag == "tr" and self.cells:
            self.rows.append(self.cells)
            if len(self.rows) > 500 or len(self.cells) > 100:
                raise AppError("表格行列超出处理上限", 422)
            self.cells = []
        elif tag == "table":
            self.depth = max(0, self.depth - 1)


def parse_table(html):
    parser = TableHTML()
    parser.feed(html)
    parser.close()
    if parser.depth or parser.cell is not None:
        raise AppError("表格HTML结构未闭合", 422)
    occupied, grid, cells = {}, [], []
    for row_index, row in enumerate(parser.rows):
        column = 0
        for cell in row:
            while (row_index, column) in occupied:
                column += 1
            if row_index + cell["rowspan"] > 500 or column + cell["colspan"] > 100:
                raise AppError("表格展开范围超限", 422)
            entry = {**cell, "row": row_index, "column": column}
            cells.append(entry)
            for r in range(row_index, row_index + cell["rowspan"]):
                for c in range(column, column + cell["colspan"]):
                    if (r, c) in occupied:
                        raise AppError("表格合并单元格重叠", 422)
                    occupied[r, c] = (
                        cell["text"] if (r, c) == (row_index, column) else None
                    )
            column += cell["colspan"]
    width = max((column + 1 for _, column in occupied), default=0)
    height = max((row + 1 for row, _ in occupied), default=0)
    for r in range(height):
        grid.append([occupied.get((r, c)) for c in range(width)])
    return {
        "cells": cells,
        "rows": grid,
        "row_count": height,
        "column_count": width,
        "header_signature": grid[0] if grid else [],
        "review_status": "pending",
    }


def continuation_candidates(tables):
    pairs = []
    for previous, current in pairwise(tables):
        if previous.get("page") is None or current.get("page") != previous["page"] + 1:
            continue
        same_header = previous.get("header_signature") and previous.get(
            "header_signature"
        ) == current.get("header_signature")
        continued = bool(
            re.search(
                r"续表|续\)|continued", str(current.get("caption", "")), re.IGNORECASE
            )
        )
        if same_header or continued:
            pairs.append(
                {
                    "first": previous["id"],
                    "second": current["id"],
                    "status": "needs_review",
                    "merged": False,
                    "reason": "continued_caption" if continued else "matching_header",
                }
            )
    return pairs
