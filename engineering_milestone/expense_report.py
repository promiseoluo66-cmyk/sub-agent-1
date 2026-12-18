#!/usr/bin/env python3
"""Expense report CLI for validated CSV expense data."""
from __future__ import annotations

import csv
import io
import sys
from collections import OrderedDict
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Dict, List, Optional

REQUIRED_COLUMNS = ["date", "category", "description", "amount"]


class ExpenseError(Exception):
    """Raised when the expense CSV is invalid or cannot be read."""


class ExpenseReport:
    """Holds parsed expense rows and computes exact decimal totals."""

    def __init__(self, rows: List[Dict[str, str]]) -> None:
        self.rows = rows

    @property
    def total(self) -> Decimal:
        return sum((Decimal(row["amount"]) for row in self.rows), Decimal("0"))

    def category_totals(self) -> "OrderedDict[str, Decimal]":
        totals: "OrderedDict[str, Decimal]" = OrderedDict()
        for row in self.rows:
            category = row["category"]
            totals[category] = totals.get(category, Decimal("0")) + Decimal(row["amount"])
        return totals


def _parse_date(raw: str, line_no: int) -> str:
    value = (raw or "").strip()
    if not value:
        raise ExpenseError(f"Line {line_no}: missing date")
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise ExpenseError(f"Line {line_no}: invalid date {raw!r}; expected YYYY-MM-DD")
    if parsed.isoformat() != value:
        raise ExpenseError(f"Line {line_no}: invalid date {raw!r}; expected YYYY-MM-DD")
    return value


def _parse_amount(raw: str, line_no: int) -> Decimal:
    text = (raw or "").strip()
    if not text:
        raise ExpenseError(f"Line {line_no}: missing amount value")
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise ExpenseError(f"Line {line_no}: invalid amount {raw!r}")
    if not value.is_finite():
        raise ExpenseError(f"Line {line_no}: invalid amount {raw!r}")
    if value < 0:
        raise ExpenseError(f"Line {line_no}: negative amount {raw!r} is not allowed")
    return value


def load_expenses(path: Path) -> ExpenseReport:
    """Load and validate a CSV file. Additional columns are permitted."""
    if not path.exists():
        raise ExpenseError(f"File not found: {path}")
    if not path.is_file():
        raise ExpenseError(f"Not a file: {path}")
    try:
        raw_text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise ExpenseError(f"Could not read {path}: {exc}")
    if not raw_text.strip():
        raise ExpenseError(f"CSV file is empty: {path}")

    reader = csv.reader(io.StringIO(raw_text, newline=""), strict=True)
    try:
        header = [column.strip() for column in next(reader)]
    except StopIteration:
        raise ExpenseError(f"CSV file is empty: {path}")
    except csv.Error as exc:
        raise ExpenseError(f"Invalid CSV header: {exc}")

    duplicates = sorted({name for name in REQUIRED_COLUMNS if header.count(name) > 1})
    if duplicates:
        raise ExpenseError("Duplicate required column(s): " + ", ".join(duplicates))
    missing = [name for name in REQUIRED_COLUMNS if name not in header]
    if missing:
        raise ExpenseError("Missing required column(s): " + ", ".join(missing))

    index = {name: header.index(name) for name in REQUIRED_COLUMNS}
    rows: List[Dict[str, str]] = []
    try:
        for line_no, raw_row in enumerate(reader, start=2):
            if not raw_row or all(not cell.strip() for cell in raw_row):
                continue
            if len(raw_row) != len(header):
                raise ExpenseError(
                    f"Line {line_no}: malformed row (expected {len(header)} fields, got {len(raw_row)})"
                )
            category = raw_row[index["category"]].strip()
            description = raw_row[index["description"]].strip()
            if not category:
                raise ExpenseError(f"Line {line_no}: missing category")
            if not description:
                raise ExpenseError(f"Line {line_no}: missing description")
            expense_date = _parse_date(raw_row[index["date"]], line_no)
            amount = _parse_amount(raw_row[index["amount"]], line_no)
            rows.append({
                "date": expense_date,
                "category": category,
                "description": description,
                "amount": str(amount),
            })
    except csv.Error as exc:
        raise ExpenseError(f"Invalid CSV data: {exc}")

    if not rows:
        raise ExpenseError(f"CSV file contains no expense rows: {path}")
    return ExpenseReport(rows)


def format_report(report: ExpenseReport) -> str:
    lines = ["Expense Report", "=" * 40, f"Transactions: {len(report.rows)}", "", "Totals by category:"]
    for category, amount in report.category_totals().items():
        lines.append(f"  {category:<20} {amount:>12.2f}")
    lines.extend(["-" * 40, f"  {'TOTAL':<20} {report.total:>12.2f}"])
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("Usage: python expense_report.py <expenses.csv>", file=sys.stderr)
        return 2
    try:
        report = load_expenses(Path(args[0]))
    except ExpenseError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(format_report(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
