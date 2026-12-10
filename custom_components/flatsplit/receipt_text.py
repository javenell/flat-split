"""Prompt for, and parsing of, AI receipt extraction. No Home Assistant imports."""

from __future__ import annotations

import json
import re
from typing import Any, Dict

RECEIPT_PROMPT = """You are reading a shop receipt or bill. Reply with ONLY a JSON object, no other text:
{"merchant": string, "date": "YYYY-MM-DD" or null, "total": number, "items": [{"name": string, "amount": number}]}
Rules:
- "amount" is the final price of that line (quantity x unit price), as a plain number with no currency symbol.
- Include discounts, coupons and savings as separate items with NEGATIVE amounts.
- If tax, delivery, service or tip is charged ON TOP of item prices, add it as its own item. If prices already include tax, do not add a tax line.
- Do not include subtotal, total, payment, change, or loyalty point lines as items.
- "total" is the amount actually charged.
- Keep item names short and readable (expand obvious abbreviations)."""


class ReceiptParseError(ValueError):
    """The AI response wasn't usable."""


def _num_to_cents(value: Any) -> int:
    if isinstance(value, (int, float)):
        return int(round(float(value) * 100))
    text = re.sub(r"[^\d.\-]", "", str(value).replace(",", ""))
    if not text:
        raise ReceiptParseError(f"Bad amount {value!r}")
    return int(round(float(text) * 100))


def parse_ai_receipt(response: Any) -> Dict[str, Any]:
    """Turn an AI Task response (dict or JSON-ish text) into cents."""
    if isinstance(response, str):
        text = response.strip()
        text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.MULTILINE).strip()
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise ReceiptParseError("The AI didn't return any receipt data")
        try:
            data = json.loads(text[start:end + 1])
        except json.JSONDecodeError as err:
            raise ReceiptParseError("The AI returned something that isn't valid JSON") from err
    elif isinstance(response, dict):
        data = response
    else:
        raise ReceiptParseError("Unexpected AI response")

    items = []
    for item in data.get("items") or []:
        try:
            amount = _num_to_cents(item.get("amount"))
        except (ReceiptParseError, ValueError, TypeError):
            continue
        if amount == 0:
            continue
        items.append({"name": str(item.get("name") or "Item").strip()[:80], "amount": amount})

    total = None
    if data.get("total") not in (None, ""):
        try:
            total = _num_to_cents(data["total"])
        except (ReceiptParseError, ValueError):
            total = None
    if total is None:
        total = sum(i["amount"] for i in items)

    receipt_date = data.get("date")
    if not (isinstance(receipt_date, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", receipt_date)):
        receipt_date = None

    return {
        "merchant": str(data.get("merchant") or "").strip()[:80],
        "date": receipt_date,
        "total": total,
        "items": items,
        "item_sum": sum(i["amount"] for i in items),
    }
