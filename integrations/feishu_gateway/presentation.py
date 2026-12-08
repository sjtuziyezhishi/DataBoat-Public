"""Deterministic message planning that retains the entire backend text."""
import json
from table_rendering import blocks, table_element

CARD_BUDGET = 6000
TEXT_BUDGET = 4500


def card(payload):
    elements = [{"tag": "markdown", "content": payload["text"]}]
    source = payload.get("origin_request_id") or payload.get("request_id")
    if source and payload.get("type") in ("restored_answer", "suggestion"):
        elements.append({"tag": "note", "elements": [{"tag": "plain_text", "content": "来源请求 " + source}]})
    if payload.get("tokens"):
        elements.append({"tag": "action", "actions": [
            {"tag": "button", "text": {"tag": "plain_text", "content": title},
             "type": style, "value": {"wenshu_token": token}}
            for title, style, token in zip(("确认", "忽略"), ("primary", "default"), payload["tokens"])
        ]})
    title = "智能问数"
    if payload.get("type") == "restored_answer":
        title = "恢复的历史答案"
    elif payload.get("type") == "suggestion":
        title = "恢复的待确认建议" if payload.get("recovered") else "待确认建议"
    return {"header": {"title": {"tag": "plain_text", "content": title}}, "elements": elements}


def split_text(text):
    parts = []
    current = []
    size = 0
    for character in text:
        width = len(character.encode("utf-8"))
        if current and size + width > TEXT_BUDGET:
            parts.append("".join(current))
            current = []
            size = 0
        current.append(character)
        size += width
    if current:
        parts.append("".join(current))
    return parts


def plan_messages(payload):
    if payload.get("_plan_version", 2) >= 3:
        return plan_current(payload)
    text = payload["text"]
    candidate = card(payload)
    legacy = payload.get("_plan_version", 2) == 1
    card_size = len(text.encode()) if legacy else len(json.dumps(candidate, ensure_ascii=False).encode())
    if payload["type"] in ("answer", "restored_answer", "progress", "suggestion") and card_size <= CARD_BUDGET:
        return [("interactive", candidate)]
    # Preserve earlier part boundaries and UUID indices for retrying old outbox
    # records. New records use a byte budget.
    chunks = [text[i:i + 1500] for i in range(0, len(text), 1500)] if legacy else split_text(text)
    parts = [("text", {"text": part}) for part in chunks]
    if payload["type"] == "restored_answer":
        origin = payload.get("origin_request_id") or payload.get("request_id") or "未提供"
        parts.insert(0, ("text", {"text": "恢复的历史答案，来源请求 " + origin}))
    if payload.get("tokens"):
        prompt = "是否保存上方的建议？"
        if payload.get("request_id"):
            prompt += "\n来源请求 " + payload["request_id"]
        parts.append(("interactive", card(dict(type="suggestion", text=prompt, tokens=payload["tokens"],
                                              recovered=payload.get("recovered")))))
    return parts


def needs_source_file(text):
    if len(text.encode("utf-8")) > TEXT_BUDGET:
        return True
    for block in blocks(text):
        if block["kind"] == "table" and (len(block["rows"]) > 10 or len(block["headers"]) > 5
                or any(len(value) > 32 for row in [block["headers"], *block["rows"]] for value in row)):
            return True
    return False


def current_card(payload, elements):
    result = card(payload)
    result["elements"] = elements + result["elements"][1:]
    if payload["type"] == "result_status":
        result["header"]["title"]["content"] = payload["title"]
        result["header"]["template"] = "red" if payload.get("outcome") in {"denied", "error"} else "orange"
    return result


def card_bytes(value):
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def plan_current(payload):
    if payload["type"] not in {"answer", "restored_answer", "progress", "suggestion", "result_status"}:
        return [("text", {"text": value}) for value in split_text(payload["text"])]
    parsed = blocks(payload["text"]) if payload["type"] in {"answer", "restored_answer"} else [
        {"kind": "text", "text": payload["text"]}]
    elements = [table_element(block["headers"], block["rows"]) if block["kind"] == "table"
                else {"tag": "markdown", "content": block["text"]} for block in parsed]
    candidate = current_card(payload, elements)
    if sum(block["kind"] == "table" for block in parsed) <= 5 and card_bytes(candidate) <= CARD_BUDGET:
        return [("interactive", candidate)]
    base = {k: v for k, v in payload.items() if k != "tokens"}
    cards = []

    def add_text(text):
        while text:
            low, high, length = 1, len(text), 0
            while low <= high:
                middle = (low + high) // 2
                value = current_card(base, [{"tag": "markdown", "content": text[:middle]}])
                if card_bytes(value) <= CARD_BUDGET - 128:
                    length, low = middle, middle + 1
                else:
                    high = middle - 1
            if not length:
                raise ValueError("Message metadata exceeds card budget")
            cards.append(current_card(base, [{"tag": "markdown", "content": text[:length]}]))
            text = text[length:]

    for block in parsed:
        if block["kind"] == "text":
            add_text(block["text"])
            continue
        headers, rows = block["headers"], block["rows"]
        def table_card(selected, offset):
            note = {"tag": "note", "elements": [{"tag": "plain_text", "content":
                    "第{}—{}行，共{}行。单元格内容可点击或悬停查看。".format(offset + 1, offset + len(selected), len(rows))}]}
            return current_card(base, [table_element(headers, selected), note])
        if any(card_bytes(table_card([row], index)) > CARD_BUDGET - 128 for index, row in enumerate(rows)):
            add_text(block["text"])
            continue
        selected, offset = [], 0
        for row in rows:
            if selected and (len(selected) >= 10 or card_bytes(table_card(selected + [row], offset)) > CARD_BUDGET - 128):
                cards.append(table_card(selected, offset))
                offset += len(selected)
                selected = []
            selected.append(row)
        if selected:
            cards.append(table_card(selected, offset))
    if payload.get("tokens"):
        cards.append(card({**payload, "text": "是否保存上方的建议？"}))
    for index, value in enumerate(cards, 1):
        value["header"]["title"]["content"] += " · {}/{}".format(index, len(cards))
        if card_bytes(value) > CARD_BUDGET:
            raise ValueError("Card exceeds budget")
    return [("interactive", value) for value in cards]
