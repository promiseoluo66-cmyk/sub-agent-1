#!/usr/bin/env python3
"""Unit tests for engineering_milestone/expense_report.py.

Run with:
    python engineering_milestone/test_expense_report.py
"""

import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "expense_report.py")


def run_cli(csv_path):
    """Run the expense report CLI against a CSV path and capture output."""
    return subprocess.run(
        [sys.executable, SCRIPT, csv_path],
        capture_output=True,
        text=True,
    )


class ExpenseReportTestCase(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)

    def write_csv(self, content, name="expenses.csv"):
        path = os.path.join(self._tmpdir.name, name)
        with open(path, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
        return path

    # --- valid input -----------------------------------------------------
    def test_valid_input_succeeds(self):
        path = self.write_csv(
            "date,category,description,amount\n"
            "2024-01-05,Travel,Train ticket,42.50\n"
            "2024-01-06,Meals,Team lunch,18.75\n"
        )
        result = run_cli(path)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("61.25", result.stdout)

    def test_category_totals(self):
        path = self.write_csv(
            "date,category,description,amount\n"
            "2024-02-01,Travel,Flight,300.00\n"
            "2024-02-02,Travel,Taxi,25.50\n"
            "2024-02-03,Meals,Dinner,40.00\n"
            "2024-02-04,Office,Notebook,9.50\n"
        )
        result = run_cli(path)
        self.assertEqual(result.returncode, 0, result.stderr)
        out = result.stdout
        # Grand total: 300 + 25.50 + 40 + 9.50 = 375.00
        self.assertIn("375.00", out)
        # Category totals
        self.assertIn("Travel", out)
        self.assertIn("325.50", out)
        self.assertIn("Meals", out)
        self.assertIn("40.00", out)
        self.assertIn("Office", out)
        self.assertIn("9.50", out)

    # --- empty file ------------------------------------------------------
    def test_empty_file_fails(self):
        path = self.write_csv("")
        result = run_cli(path)
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(result.stderr.strip(), "expected an error message")

    def test_header_only_file_fails(self):
        path = self.write_csv("date,category,description,amount\n")
        result = run_cli(path)
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(result.stderr.strip(), "expected an error message")

    # --- missing columns -------------------------------------------------
    def test_missing_columns_fails(self):
        path = self.write_csv(
            "date,category,amount\n"
            "2024-01-05,Travel,42.50\n"
        )
        result = run_cli(path)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("description", result.stderr.lower())

    def test_missing_required_column_entirely(self):
        path = self.write_csv(
            "date,description,amount\n"
            "2024-01-05,Train ticket,42.50\n"
        )
        result = run_cli(path)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("category", result.stderr.lower())

    # --- invalid amounts -------------------------------------------------
    def test_invalid_amount_fails(self):
        path = self.write_csv(
            "date,category,description,amount\n"
            "2024-01-05,Travel,Train ticket,not-a-number\n"
        )
        result = run_cli(path)
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(result.stderr.strip(), "expected an error message")

    def test_empty_amount_fails(self):
        path = self.write_csv(
            "date,category,description,amount\n"
            "2024-01-05,Travel,Train ticket,\n"
        )
        result = run_cli(path)
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(result.stderr.strip(), "expected an error message")

    # --- negative amounts ------------------------------------------------
    def test_negative_amount_fails(self):
        path = self.write_csv(
            "date,category,description,amount\n"
            "2024-01-05,Travel,Train ticket,-10.00\n"
        )
        result = run_cli(path)
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(result.stderr.strip(), "expected an error message")

    # --- malformed rows --------------------------------------------------
    def test_malformed_row_too_few_fields_fails(self):
        path = self.write_csv(
            "date,category,description,amount\n"
            "2024-01-05,Travel\n"
        )
        result = run_cli(path)
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(result.stderr.strip(), "expected an error message")

    def test_malformed_row_too_many_fields_fails(self):
        path = self.write_csv(
            "date,category,description,amount\n"
            "2024-01-05,Travel,Train ticket,42.50,extra\n"
        )
        result = run_cli(path)
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(result.stderr.strip(), "expected an error message")

    def test_missing_file_fails(self):
        missing = os.path.join(self._tmpdir.name, "does_not_exist.csv")
        result = run_cli(missing)
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(result.stderr.strip(), "expected an error message")


if __name__ == "__main__":
    unittest.main(verbosity=2)
