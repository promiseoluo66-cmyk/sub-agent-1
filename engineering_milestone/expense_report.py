#!/usr/bin/env python3
"""Expense report CLI.

Reads a CSV file of expenses and prints the total and per-category totals.

Required CSV columns: date, category, description, amount
"""

from __future__ import annotations

import csv
import sys
from collections import OrderedDict
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Dict, List

REQUIRED_COLUMNS = ["date", "category", "description", "amount"]


class ExpenseError(Exception):
    """Raised when the expense CSV is invalid."""


class ExpenseReport:
    """Holds parsed expense rows and computed totals."""

    def __init__(self, rows: List[Dict[str, str]]) -> None:
        self.rows = rows

    @property
    def total(self) -> Decimal:
        total = Decimal("0")
        for row in self.rows:
            total += Decimal(row["amount"])
        return total

    def category_totals(self) -> "OrderedDict[str, Decimal]":
        totals: "OrderedDict[str, Decimal]" = OrderedDict()
        for row in self.rows:
            category = row["category"]
            totals[category] = totals.get(category, Decimal("0")) + Decimal(row["amount"])
        return totals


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
    """Load and validate an expense CSV file."""
    if not path.exists():
        raise ExpenseError(f"File not found: {path}")
    if not path.is_file():
        raise ExpenseError(f"Not a file: {path}")

    try:
        raw_text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise ExpenseError(f"Could not read {path}: {exc}")

    if not raw_text.strip():
        raise ExpenseError(f"CSV file is empty: {path}")

    reader = csv.reader(raw_text.splitlines())
    try:
        header = next(reader)
    except StopIteration:
        raise ExpenseError(f"CSV file is empty: {path}")

    header = [col.strip() for col in header]
    missing = [col for col in REQUIRED_COLUMNS if col not in header]
    if missing:
        raise ExpenseError(
            "Missing required column(s): " + ", ".join(missing)
        )

    index = {name: header.index(name) for name in REQUIRED_COLUMNS}
    rows: List[Dict[str, str]] = []

    for line_no, raw_row in enumerate(reader, start=2):
        if not raw_row or all(not cell.strip() for cell in raw_row):
            continue
        if len(raw_row) != len(header):
            raise ExpenseError(
                f"Line {line_no}: malformed row (expected {len(header)} fields, got {len(raw_row)})"
            )

        date = raw_row[index["date"]].strip()
        category = raw_row[index["category"]].strip()
        description = raw_row[index["description"]].strip()
        amount_raw = raw_row[index["amount"]]

        if not date:
            raise ExpenseError(f"Line {line_no}: missing date")
        if not category:
            raise ExpenseError(f"Line {line_no}: missing category")
        if not description:
            raise ExpenseError(f"Line {line_no}: missing description")

        amount = _parse_amount(amount_raw, line_no)

        rows.append(
            {
                "date": date,
                "category": category,
                "description": description,
                "amount": str(amount),
            }
        )

    if not rows:
        raise ExpenseError(f"CSV file contains no expense rows: {path}")

    return ExpenseReport(rows)


def format_report(report: ExpenseReport) -> str:
    """Return a human-readable report string."""
    lines: List[str] = []
    lines.append("Expense Report")
    lines.append("=" * 40)
    lines.append(f"Transactions: {len(report.rows)}")
    lines.append("")
    lines.append("Totals by category:")
    for category, amount in report.category_totals().items():
        lines.append(f"  {category:<20} {amount:>12.2f}")
    lines.append("-" * 40)
    lines.append(f"  {'TOTAL':<20} {report.total:>12.2f}")
    return "\n".join(lines)


def main(argv: List[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("Usage: python expense_report.py <expenses.csv>", file=sys.stderr)
        return 2

    path = Path(args[0])
    try:
        report = load_expenses(path)
    except ExpenseError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(format_report(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
