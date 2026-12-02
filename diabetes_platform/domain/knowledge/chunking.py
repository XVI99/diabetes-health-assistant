# 第3阶段实现；对应讲解见 doc/03 阶段教程。
"""Structure-preserving chunks with stable section and asset provenance."""

import re
from html.parser import HTMLParser
from urllib.parse import unquote
from uuid import NAMESPACE_URL, uuid5


def windows(text, size=400, overlap=80):
    if size < 1 or not 0 <= overlap < size:
        raise ValueError("切片窗口参数不正确")
    result = []
    for start in range(0, len(text), size - overlap):
        piece = text[start : start + size].strip()
        if piece:
            result.append(piece)
        if start + size >= len(text):
            break
    return result


def _fence(line):
    match = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
    return match.groups() if match else None


def _closes_fence(marker, opened):
    return marker and marker[0][0] == opened[0] and len(marker[0]) >= len(opened) and not marker[1].strip()


def _sections(text):
    """Read ATX headings outside code fences and retain preamble evidence."""
    stack, body, result = [], [], []
    opened_fence = None

    def flush():
        value = "\n".join(body).strip()
        if value:
            result.append(([heading for _, heading in stack], value))
        body.clear()

    for line in text.splitlines():
        marker = _fence(line)
        if opened_fence:
            body.append(line)
            if _closes_fence(marker, opened_fence):
                opened_fence = None
            continue
        if marker:
            opened_fence = marker[0]
            body.append(line)
            continue
        heading = re.match(r"^ {0,3}(#{1,6})(?:[ \t]+(.*)|[ \t]*)$", line)
        if heading:
            flush()
            level = len(heading[1])
            label = re.sub(r"[ \t]+#+[ \t]*$", "", heading[2] or "").strip() or "未命名章节"
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, label))
        else:
            body.append(line)
    flush()
    return result


def _markdown_cells(line):
    # Escaped pipes belong to a value, not a new column.
    value = line.strip()
    if value.startswith("|"):
        value = value[1:]
    if value.endswith("|") and not value.endswith("\\|"):
        value = value[:-1]
    return [cell.strip().replace(r"\|", "|") for cell in re.split(r"(?<!\\)\|", value)]


def _table_row(headers, values, number):
    fields = []
    for index in range(max(len(headers), len(values))):
        label = headers[index] if index < len(headers) and headers[index] else f"列{index + 1}"
        value = values[index] if index < len(values) and values[index] else "（空）"
        fields.append(f"{label}：{value}")
    return f"表格第{number}行：" + "；".join(fields)


class _HTMLTable(HTMLParser):
    """Collect cells before expanding spans without an optional HTML library."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows, self.current_row, self.cell = [], None, None
        self.caption, self.in_caption = [], False

    def handle_starttag(self, tag, attrs):
        if tag == "caption":
            self.in_caption = True
        elif tag == "tr":
            self.current_row = []
        elif tag in {"td", "th"}:
            attributes, spans = dict(attrs), []
            for name in ("rowspan", "colspan"):
                try:
                    spans.append(min(1000, max(1, int(attributes.get(name) or 1))))
                except (TypeError, ValueError):
                    spans.append(1)
            self.cell = {"text": [], "heading": tag == "th", "rowspan": spans[0], "colspan": spans[1]}
        elif tag in {"br", "p", "div"} and self.cell is not None:
            self.cell["text"].append(" ")

    def handle_data(self, data):
        if self.cell is not None:
            self.cell["text"].append(data)
        elif self.in_caption:
            self.caption.append(data)

    def handle_endtag(self, tag):
        if tag in {"td", "th"} and self.cell is not None:
            if self.current_row is None:
                self.current_row = []
            self.current_row.append(self.cell)
            self.cell = None
        elif tag == "tr" and self.current_row is not None:
            self.rows.append(self.current_row)
            self.current_row = None
        elif tag == "caption":
            self.in_caption = False


def _html_table(text):
    table = _HTMLTable()
    table.feed(text)
    table.close()
    if table.current_row:
        table.rows.append(table.current_row)
    if not table.rows:
        return text  # Unrecognised tables remain visible instead of disappearing.
    cells = {}
    for row_index, row in enumerate(table.rows):
        column = 0
        for cell in row:
            while (row_index, column) in cells:
                column += 1
            value = re.sub(r"\s+", " ", "".join(cell["text"])).strip()
            for row_offset in range(cell["rowspan"]):
                for column_offset in range(cell["colspan"]):
                    cells[row_index + row_offset, column + column_offset] = value
            column += cell["colspan"]
    if not cells:
        return text
    width = max(column for _, column in cells) + 1
    height = max(row for row, _ in cells) + 1
    grid = [[cells.get((row, column), "") for column in range(width)] for row in range(height)]
    has_heading = any(cell["heading"] for cell in table.rows[0])
    headers = grid[0] if has_heading else [f"列{index + 1}" for index in range(width)]
    data = grid[1:] if has_heading else grid
    rows = [_table_row(headers, values, index + 1) for index, values in enumerate(data)]
    if not data:
        rows.append("表格列：" + "；".join(headers))
    if table.caption:
        rows.insert(0, "表格：" + "".join(table.caption).strip())
    return "\n\n".join(rows)


def _normalise_tables(text):
    """Linearise tables outside fences; each row retains its header labels."""
    lines, result, index, opened_fence = text.splitlines(), [], 0, None
    while index < len(lines):
        line = lines[index]
        marker = _fence(line)
        if opened_fence:
            result.append(line)
            if _closes_fence(marker, opened_fence):
                opened_fence = None
            index += 1
            continue
        if marker:
            opened_fence = marker[0]
            result.append(line)
            index += 1
            continue
        if "<table" in line.lower():
            table_lines = [line]
            while "</table>" not in table_lines[-1].lower() and index + 1 < len(lines):
                index += 1
                table_lines.append(lines[index])
            raw = "\n".join(table_lines)
            result.append(re.sub(r"<table\b[^>]*>.*?</table\s*>", lambda match: _html_table(match[0]), raw, flags=re.I | re.S))
            index += 1
            continue
        if index + 1 < len(lines) and "|" in line:
            headers, separators = _markdown_cells(line), _markdown_cells(lines[index + 1])
            if len(headers) == len(separators) and all(re.fullmatch(r":?-{3,}:?", cell) for cell in separators):
                index += 2
                row_number = 0
                while index < len(lines) and "|" in lines[index] and lines[index].strip():
                    row_number += 1
                    result.extend([_table_row(headers, _markdown_cells(lines[index]), row_number), ""])
                    index += 1
                if not row_number:
                    result.append("表格列：" + "；".join(headers))
                continue
        result.append(line)
        index += 1
    return "\n".join(result).strip()


def _paragraphs(text):
    result, lines, opened_fence = [], [], None
    for line in text.splitlines():
        marker = _fence(line)
        if not line.strip() and opened_fence is None:
            if lines:
                result.append("\n".join(lines).strip())
                lines = []
            continue
        lines.append(line)
        if opened_fence is None and marker:
            opened_fence = marker[0]
        elif opened_fence and _closes_fence(marker, opened_fence):
            opened_fence = None
    if lines:
        result.append("\n".join(lines).strip())
    return [value for value in result if value]


def _protected_spans(text, hard_budget):
    """Keep links, ordinary table rows and number/unit pairs indivisible."""
    patterns = [
        r"!?\[[^\]\n]*\]\([^\)\n]+\)",
        r"/api/knowledge/versions/[^\s)>\"']+/assets/[^\s)>\"']+",
        r"(?<![\w.])\d+(?:\.\d+)?[ \t]*(?:[%℃°]|[A-Za-zµμ]+(?:/[A-Za-zµμ0-9²^]+)?|毫摩尔/升|千克|毫克|克|天|岁|次)",
    ]
    spans = [match.span() for pattern in patterns for match in re.finditer(pattern, text)]
    for row in re.finditer(r"(?m)^表格第\d+行：[^\n]+", text):
        if len(row[0]) <= hard_budget:
            spans.append(row.span())
        else:
            # Large rows can overflow a window; keep each ordinary key/value
            # field together before falling back within an oversized field.
            spans.extend(
                (row.start() + field.start(), row.start() + field.end())
                for field in re.finditer(r"[^；]+", row[0])
                if len(field[0]) <= hard_budget
            )
    merged = []
    for start, end in sorted(spans):
        if merged and start < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def _safe_character_parts(text, size, hard_budget):
    """Last-resort character cuts may move to an atomic evidence boundary."""
    spans = _protected_spans(text, hard_budget)
    if any(end - start > hard_budget for start, end in spans):
        raise ValueError("图片链接或数值单位超过切片预算，请先规范文档中的超长引用")
    result, start = [], 0
    while start < len(text):
        end = min(len(text), start + size)
        for protected_start, protected_end in spans:
            if protected_start < end < protected_end:
                end = protected_start if protected_start > start else protected_end
                break
        piece = text[start:end].strip()
        if piece:
            result.append(piece)
        start = end
    return result


def _sentences(text, hard_budget):
    # A decimal point in 5.6 mmol/L and punctuation inside URLs are not sentence
    # boundaries. Splitting there could disconnect a measurement from its unit.
    spans = _protected_spans(text, hard_budget)
    result, start = [], 0
    for match in re.finditer(r"[。！？；;]|[.!?](?=\s|$)", text):
        boundary = match.end()
        if any(left < boundary < right for left, right in spans):
            continue
        result.append(text[start:boundary])
        start = boundary
    if start < len(text):
        result.append(text[start:])
    return result


def _paragraph_units(text, budget, hard_budget=None):
    hard_budget = hard_budget or budget
    result = []
    for paragraph in _paragraphs(text):
        whole_atom = any(start == 0 and end == len(paragraph) for start, end in _protected_spans(paragraph, hard_budget))
        if len(paragraph) <= budget or whole_atom and len(paragraph) <= hard_budget:
            result.append(paragraph)
            continue
        current = ""
        for sentence in _sentences(paragraph, hard_budget):
            if not sentence:
                continue
            if len(current) + len(sentence) > budget and current:
                result.append(current.strip())
                current = ""
            if len(sentence) > budget:
                result.extend(_safe_character_parts(sentence, budget, hard_budget))
            else:
                current += sentence
        if current.strip():
            result.append(current.strip())
    return result


def _cosine(a, b):
    if len(a) != len(b) or not a:
        raise ValueError("语义切分向量维度不一致或为空")
    denominator = sum(value * value for value in a) ** 0.5 * sum(value * value for value in b) ** 0.5
    return sum(x * y for x, y in zip(a, b)) / denominator if denominator else 0


def _pack(units, budget, vectors=None):
    result, current = [], ""
    for index, unit in enumerate(units):
        boundary = vectors is not None and index > 0 and _cosine(vectors[index - 1], vectors[index]) < 0.55
        if current and (len(current) + len(unit) + 2 > budget or boundary):
            result.append(current)
            current = ""
        current += ("\n\n" if current else "") + unit
    if current:
        result.append(current)
    return result


def _sliding_parts(units, budget, overlap=80):
    """Slide over complete evidence units, retaining a shared tail per window.

    Ordinary units are at most half a window, so a previous unit and a new unit
    fit together. A long atomic image link/table row takes priority over overlap;
    it is never cut merely to fill an exact 80-character overlap.
    """
    result, current = [], []
    for unit in units:
        if current and len("\n\n".join([*current, unit])) > budget:
            result.append("\n\n".join(current))
            retained = []
            for previous in reversed(current):
                candidate = [previous, *retained]
                if len("\n\n".join([*candidate, unit])) > budget:
                    break
                retained = candidate
                if len("\n\n".join(retained)) >= overlap:
                    break
            current = retained
        current.append(unit)
    if current:
        result.append("\n\n".join(current))
    return result


def _limited(text, budget):
    marker = "…[已截断]"
    return text if len(text) <= budget else text[: budget - len(marker)] + marker


def _parent_context(prefix, body, part):
    if len(prefix) + len(body) <= 1600:
        if part in body:
            return prefix + body
        # Reassembled sentence/character units may insert paragraph separators.
        # Preserve the retrieved child verbatim, alongside the same-section text.
        return _limited(prefix + part + "\n\n[本节原文]\n" + body, 1600)
    # A late child must survive expansion: truncating every parent from the
    # beginning would replace a retrieved late-page fact with unrelated text.
    marker = "…[已截断]"
    budget = 1600 - len(prefix) - len(marker)
    position = body.find(part)
    if position >= 0:
        start = max(0, position - max(0, budget - len(part)) // 2)
        return prefix + body[start : start + budget] + marker
    # Paragraph normalization can prevent exact substring location. In that case
    # mark the additional context as an excerpt and retain the entire child.
    label = "\n\n[本节开头节选]\n"
    return prefix + part + label + body[: max(0, budget - len(part) - len(label))] + marker


async def chunk_pages(pages, version_id, title, source_url, strategy="small_to_big", embedder=None):
    """Return deterministic chunks without crossing pages or Markdown sections.

    Structured/semantic children have an 800-character budget; earlier strategies
    retain a 400-character budget. Parent context always belongs to the same
    actual section, is bounded at 1,600 characters and explicitly marks truncation.
    """
    if strategy not in {"structured", "sliding", "small_to_big", "semantic"}:
        raise ValueError("未知切片策略")
    if strategy == "semantic" and (embedder is None or not embedder.enabled):
        raise ValueError("语义切分需要配置真实Embedding，不用字符哈希替代")
    result = []
    size = 800 if strategy in {"structured", "semantic"} else 400
    for page_index, page in enumerate(pages):
        for section_index, (path, raw_body) in enumerate(_sections(page["text"])):
            body = _normalise_tables(raw_body)
            if not body:
                continue
            section_id = str(uuid5(NAMESPACE_URL, f"{version_id}:{page_index}:section:{section_index}"))
            prefix = "章节：" + _limited(" > ".join(path) if path else "正文", 160) + "\n\n"
            budget = size - len(prefix)
            sliding = strategy in {"sliding", "small_to_big"}
            unit_budget = (budget - 2) // 2 if sliding else budget
            units = _paragraph_units(body, unit_budget, hard_budget=budget)
            vectors = await embedder.embed(units) if strategy == "semantic" and units else None
            if vectors is not None and len(vectors) != len(units):
                raise ValueError("语义切分返回的向量数量与段落数量不一致")
            parts = _sliding_parts(units, budget) if sliding else _pack(units, budget, vectors)
            for part_index, part in enumerate(parts, start=1):
                text = prefix + part
                asset_ids = list(dict.fromkeys(unquote(key) for key in re.findall(
                    r"/api/knowledge/versions/[^/\s)>'\"]+/assets/([^/\s)>'\"?#]+)", text
                )))
                result.append(
                    {
                        "id": str(uuid5(NAMESPACE_URL, f"{section_id}:{part_index}")),
                        "version": version_id,
                        "title": title,
                        "url": source_url,
                        "page": page["page"],
                        "text": text,
                        "parent_text": _parent_context(prefix, body, part),
                        "strategy": strategy,
                        "section_title": path[-1] if path else "正文",
                        "section_path": path.copy(),
                        "parent_title": path[-2] if len(path) > 1 else title,
                        "section_id": section_id,
                        "part": part_index,
                        "ordinal": len(result) + 1,
                        "asset_ids": asset_ids,
                    }
                )
    return result
