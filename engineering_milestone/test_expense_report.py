#!/usr/bin/env python3
"""Unit and CLI tests for expense_report.py."""
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "expense_report.py")


def run_cli(csv_path):
    return subprocess.run([sys.executable, SCRIPT, csv_path], capture_output=True, text=True)


class ExpenseReportTestCase(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)

    def write_csv(self, content):
        path = os.path.join(self._tmpdir.name, "expenses.csv")
        with open(path, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
        return path

    def test_exact_grand_and_category_totals(self):
        path = self.write_csv(
            "date,category,description,amount\n"
            "2024-02-01,Travel,Flight,300.00\n"
            "2024-02-02,Travel,Taxi,25.50\n"
            "2024-02-03,Meals,Dinner,40.00\n"
            "2024-02-04,Office,Notebook,9.50\n"
        )
        result = run_cli(path)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, (
            "Expense Report\n" + "=" * 40 + "\nTransactions: 4\n\n"
            "Totals by category:\n"
            "  Travel                     325.50\n"
            "  Meals                       40.00\n"
            "  Office                       9.50\n"
            + "-" * 40 + "\n  TOTAL                      375.00\n"
        ))

    def test_zero_amount_is_allowed(self):
        result = run_cli(self.write_csv(
            "date,category,description,amount\n2024-01-01,Misc,No charge,0\n"
        ))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.rstrip().endswith("  TOTAL                        0.00"), result.stdout)

    def test_extra_columns_are_allowed(self):
        result = run_cli(self.write_csv(
            "date,category,description,amount,reference\n2024-01-01,Travel,Taxi,10.00,ABC-1\n"
        ))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.rstrip().endswith("  TOTAL                       10.00"), result.stdout)

    def test_multiline_csv_field_is_supported(self):
        result = run_cli(self.write_csv(
            'date,category,description,amount\n2024-01-01,Misc,"first line\nsecond line",2.00\n'
        ))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.rstrip().endswith("  TOTAL                        2.00"), result.stdout)

    def test_empty_and_header_only_files_fail(self):
        for content, expected in (("", "empty"), ("date,category,description,amount\n", "no expense rows")):
            with self.subTest(content=content):
                result = run_cli(self.write_csv(content))
                self.assertEqual(result.returncode, 1)
                self.assertIn(expected, result.stderr.lower())

    def test_missing_required_header_fails(self):
        result = run_cli(self.write_csv("date,category,amount\n2024-01-05,Travel,42.50\n"))
        self.assertEqual(result.returncode, 1)
        self.assertIn("description", result.stderr.lower())

    def test_duplicate_required_header_fails(self):
        result = run_cli(self.write_csv(
            "date,category,description,amount,amount\n2024-01-01,Travel,Train,10.00,11.00\n"
        ))
        self.assertEqual(result.returncode, 1)
        self.assertIn("duplicate required column", result.stderr.lower())

    def test_invalid_dates_fail(self):
        for invalid in ("2024-02-30", "01/31/2024", "2024-1-01", ""):
            with self.subTest(invalid=invalid):
                result = run_cli(self.write_csv(
                    f"date,category,description,amount\n{invalid},Travel,Train,10.00\n"
                ))
                self.assertEqual(result.returncode, 1)
                self.assertIn("date", result.stderr.lower())

    def test_invalid_amount_fails(self):
        result = run_cli(self.write_csv(
            "date,category,description,amount\n2024-01-05,Travel,Train,not-a-number\n"
        ))
        self.assertEqual(result.returncode, 1)
        self.assertIn("invalid amount", result.stderr.lower())

    def test_non_finite_amounts_fail(self):
        for value in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(value=value):
                result = run_cli(self.write_csv(
                    f"date,category,description,amount\n2024-01-05,Travel,Train,{value}\n"
                ))
                self.assertEqual(result.returncode, 1)
                self.assertIn("invalid amount", result.stderr.lower())

    def test_negative_amount_fails(self):
        result = run_cli(self.write_csv(
            "date,category,description,amount\n2024-01-05,Travel,Train,-10.00\n"
        ))
        self.assertEqual(result.returncode, 1)
        self.assertIn("negative amount", result.stderr.lower())

    def test_malformed_rows_fail(self):
        for row in ("2024-01-05,Travel", "2024-01-05,Travel,Train,10.00,extra"):
            with self.subTest(row=row):
                result = run_cli(self.write_csv("date,category,description,amount\n" + row + "\n"))
                self.assertEqual(result.returncode, 1)
                self.assertIn("malformed row", result.stderr.lower())

    def test_blank_category_and_description_fail(self):
        for row in ("2024-01-05,,Train,10.00", "2024-01-05,Travel,,10.00"):
            with self.subTest(row=row):
                result = run_cli(self.write_csv("date,category,description,amount\n" + row + "\n"))
                self.assertEqual(result.returncode, 1)
                self.assertTrue(result.stderr.strip())

    def test_missing_file_fails(self):
        missing = os.path.join(self._tmpdir.name, "missing.csv")
        result = run_cli(missing)
        self.assertEqual(result.returncode, 1)
        self.assertIn("file not found", result.stderr.lower())

    def test_wrong_argument_count_returns_usage(self):
        result = subprocess.run([sys.executable, SCRIPT], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("Usage:", result.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
