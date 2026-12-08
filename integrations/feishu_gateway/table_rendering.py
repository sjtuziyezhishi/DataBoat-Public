"""Conservative formatting parser. Never infers values, units or business meaning."""
import re


def cells(line):
    value = line.strip()
    if "|" not in value or "\\" in value or "`" in value:
        return None
    if value.startswith("|"):
        value = value[1:]
    if value.endswith("|"):
        value = value[:-1]
    return [part.strip() for part in value.split("|")]


def blocks(text):
    lines = text.splitlines(keepends=True)
    result, plain = [], []
    position, fence = 0, None
    while position < len(lines):
        line = lines[position]
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if marker:
            tag = marker.group(1)
            if fence is None:
                fence = (tag[0], len(tag))
            elif tag[0] == fence[0] and len(tag) >= fence[1]:
                fence = None
            plain.append(line)
            position += 1
            continue
        header = cells(line) if fence is None else None
        separator = cells(lines[position + 1]) if header and position + 1 < len(lines) else None
        if (not separator or len(header) != len(separator) or len(header) > 50
                or not all(re.fullmatch(r":?-{3,}:?", part) for part in separator)):
            plain.append(line)
            position += 1
            continue
        end, rows, valid = position + 2, [], True
        while end < len(lines) and "|" in lines[end] and lines[end].strip():
            row = cells(lines[end])
            if row is None or len(row) != len(header):
                valid = False
            rows.append(row)
            end += 1
        if not rows or not valid:
            plain.extend(lines[position:end])
        else:
            if plain:
                result.append({"kind": "text", "text": "".join(plain)})
                plain = []
            result.append({"kind": "table", "headers": header, "rows": rows,
                           "text": "".join(lines[position:end])})
        position = end
    if plain:
        result.append({"kind": "text", "text": "".join(plain)})
    return result


def table_element(headers, rows):
    return {"tag": "table", "page_size": 10, "row_height": "high",
            "freeze_first_column": True,
            "columns": [{"name": "c" + str(index), "display_name": header,
                         "data_type": "text", "width": "auto"}
                        for index, header in enumerate(headers)],
            "rows": [{"c" + str(index): value for index, value in enumerate(row)} for row in rows]}
