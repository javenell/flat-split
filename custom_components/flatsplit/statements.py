"""Bank statement parsing (CSV and OFX/QFX). No Home Assistant imports.

Every parser returns rows of::

    {"key": str, "date": "YYYY-MM-DD", "description": str, "amount": cents}

where ``amount`` is negative for money leaving the account. ``key`` is stable
across re-imports of the same statement so duplicates can be skipped.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from datetime import date, datetime
from typing import Dict, List, Optional

DATE_HEADERS = ["transaction date", "date", "posted date", "posting date", "processed date", "value date", "booking date"]
DESC_HEADERS = ["description", "transaction details", "details", "narrative", "payee", "name", "particulars", "memo", "merchant", "reference", "code", "other party", "transaction type"]
AMOUNT_HEADERS = ["amount", "transaction amount", "value", "amount (nzd)", "amount (aud)", "amount (gbp)", "amount (usd)", "amount (eur)", "amount (cad)"]
DEBIT_HEADERS = ["debit", "debits", "debit amount", "withdrawal", "withdrawals", "paid out", "money out", "out"]
CREDIT_HEADERS = ["credit", "credits", "credit amount", "deposit", "deposits", "paid in", "money in", "in"]
# Columns worth gluing together for the description (NZ/AU banks split these up).
DESC_EXTRA = ["payee", "other party", "particulars", "code", "reference", "memo", "details", "transaction type"]


class StatementError(ValueError):
    """Raised when a statement can't be understood."""


def parse_statement(content: str, filename: str = "", date_format: str = "auto") -> List[Dict]:
    text = content.lstrip("﻿")
    if filename.lower().endswith((".ofx", ".qfx")) or "<OFX>" in text.upper()[:5000]:
        return parse_ofx(text)
    return parse_csv(text, date_format)


# ---------------------------------------------------------------------------
# Amounts and dates
# ---------------------------------------------------------------------------


def parse_amount(raw: str) -> Optional[int]:
    """Parse '1,234.56', '-$12.00', '(12.00)', '12.00 DR', '€12,00' to cents."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text or text in {"-", "--"}:
        return None
    negative = False
    upper = text.upper()
    if upper.endswith("DR"):
        negative, text = True, text[:-2]
    elif upper.endswith("CR"):
        text = text[:-2]
    if text.startswith("(") and text.endswith(")"):
        negative, text = True, text[1:-1]
    text = re.sub(r"[^\d,.\-+]", "", text)
    if text.startswith("-"):
        negative, text = (not negative), text[1:]
    text = text.lstrip("+")
    if not text:
        return None
    # Decide which of , and . is the decimal separator.
    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        whole, _, frac = text.rpartition(",")
        text = f"{whole.replace(',', '')}.{frac}" if len(frac) in (1, 2) else text.replace(",", "")
    try:
        cents = int(round(float(text) * 100))
    except ValueError:
        return None
    return -cents if negative else cents


_DATE_PATTERNS = {
    "DMY": ["%d/%m/%Y", "%d/%m/%y", "%d-%m-%Y", "%d-%m-%y", "%d.%m.%Y", "%d %b %Y", "%d %B %Y", "%d-%b-%Y", "%d %b %y"],
    "MDY": ["%m/%d/%Y", "%m/%d/%y", "%m-%d-%Y", "%m-%d-%y", "%b %d %Y", "%B %d %Y", "%b %d, %Y"],
}
_ISO_PATTERNS = ["%Y-%m-%d", "%Y/%m/%d", "%Y%m%d"]


def detect_date_order(values: List[str]) -> str:
    """Guess DMY vs MDY from a column of dates like 03/04/2025."""
    for value in values:
        parts = re.split(r"[/\-.]", value.strip())
        if len(parts) >= 3 and parts[0].isdigit() and parts[1].isdigit() and len(parts[0]) <= 2:
            if int(parts[0]) > 12:
                return "DMY"
            if int(parts[1]) > 12:
                return "MDY"
    return "DMY"


def parse_date_text(value: str, order: str) -> Optional[date]:
    value = re.sub(r"\s+", " ", value.strip())
    if not value:
        return None
    # Also try without a trailing time ("03/04/2025 10:22", "2025-04-03T10:22:00Z").
    candidates = [value, re.sub(r"[ T]\d{1,2}:\d{2}.*$", "", value)]
    for candidate in candidates:
        for pattern in _ISO_PATTERNS + _DATE_PATTERNS[order]:
            try:
                return datetime.strptime(candidate, pattern).date()
            except ValueError:
                continue
    return None


# ---------------------------------------------------------------------------
# CSV
# ---------------------------------------------------------------------------


def _find(headers: List[str], names: List[str]) -> Optional[int]:
    for name in names:
        for idx, header in enumerate(headers):
            if header == name:
                return idx
    return None


def parse_csv(text: str, date_format: str = "auto") -> List[Dict]:
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        raise StatementError("The file is empty")
    try:
        dialect = csv.Sniffer().sniff("\n".join(lines[:20]), delimiters=",;\t|")
        delimiter = dialect.delimiter
    except csv.Error:
        delimiter = ","
    rows = list(csv.reader(io.StringIO("\n".join(lines)), delimiter=delimiter))

    # Many banks put account info above the real header row.
    header_idx = None
    for idx, row in enumerate(rows[:30]):
        lowered = [c.strip().lower() for c in row]
        if _find(lowered, DATE_HEADERS) is not None and (
            _find(lowered, AMOUNT_HEADERS) is not None or _find(lowered, DEBIT_HEADERS) is not None or _find(lowered, CREDIT_HEADERS) is not None
        ):
            header_idx = idx
            break
    if header_idx is None:
        raise StatementError(
            "Couldn't find the column headers. The CSV needs a date column and an amount (or debit/credit) column."
        )
    headers = [c.strip().lower() for c in rows[header_idx]]
    date_col = _find(headers, DATE_HEADERS)
    amount_col = _find(headers, AMOUNT_HEADERS)
    debit_col = _find(headers, DEBIT_HEADERS)
    credit_col = _find(headers, CREDIT_HEADERS)
    desc_cols = [i for i, h in enumerate(headers) if h in DESC_EXTRA]
    main_desc = _find(headers, DESC_HEADERS)
    if main_desc is not None and main_desc not in desc_cols:
        desc_cols.insert(0, main_desc)

    body = [r for r in rows[header_idx + 1:] if len(r) > date_col and r[date_col].strip()]
    order = date_format if date_format in ("DMY", "MDY") else detect_date_order([r[date_col] for r in body[:200]])

    results = []
    seen: Dict[str, int] = {}
    for row in body:
        when = parse_date_text(row[date_col], order)
        if when is None:
            continue
        amount = None
        if amount_col is not None and amount_col < len(row):
            amount = parse_amount(row[amount_col])
        if amount is None and (debit_col is not None or credit_col is not None):
            debit = parse_amount(row[debit_col]) if debit_col is not None and debit_col < len(row) else None
            credit = parse_amount(row[credit_col]) if credit_col is not None and credit_col < len(row) else None
            if debit:
                amount = -abs(debit)
            elif credit:
                amount = abs(credit)
        if not amount:
            continue
        parts = []
        for i in desc_cols:
            if i < len(row):
                value = row[i].strip()
                if value and value not in parts:
                    parts.append(value)
        description = " · ".join(parts) or "(no description)"
        base = f"{when.isoformat()}|{amount}|{description}"
        seen[base] = seen.get(base, 0) + 1
        results.append(
            {
                "key": _hash(f"{base}|{seen[base]}"),
                "date": when.isoformat(),
                "description": description,
                "amount": amount,
            }
        )
    if not results:
        raise StatementError("No transactions found in that file")
    return results


# ---------------------------------------------------------------------------
# OFX / QFX
# ---------------------------------------------------------------------------


def _tag(block: str, tag: str) -> Optional[str]:
    match = re.search(rf"<{tag}>\s*([^<\r\n]+)", block, re.IGNORECASE)
    return match.group(1).strip() if match else None


def parse_ofx(text: str) -> List[Dict]:
    blocks = re.findall(r"<STMTTRN>(.*?)(?:</STMTTRN>|(?=<STMTTRN>)|(?=</BANKTRANLIST>))", text, re.IGNORECASE | re.DOTALL)
    results = []
    seen: Dict[str, int] = {}
    for block in blocks:
        amount = parse_amount(_tag(block, "TRNAMT") or "")
        posted = _tag(block, "DTPOSTED") or ""
        if not amount or len(posted) < 8:
            continue
        try:
            when = datetime.strptime(posted[:8], "%Y%m%d").date()
        except ValueError:
            continue
        name = _tag(block, "NAME") or ""
        memo = _tag(block, "MEMO") or ""
        description = " · ".join(p for p in (name, memo) if p) or "(no description)"
        fitid = _tag(block, "FITID")
        base = f"{when.isoformat()}|{amount}|{description}"
        seen[base] = seen.get(base, 0) + 1
        key = _hash(f"fitid|{fitid}") if fitid else _hash(f"{base}|{seen[base]}")
        results.append({"key": key, "date": when.isoformat(), "description": description, "amount": amount})
    if not results:
        raise StatementError("No transactions found in that OFX file")
    return results


def _hash(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]
