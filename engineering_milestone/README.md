# Expense Report CLI

A dependency-free Python command-line tool that reads an expense CSV, validates its contents, and prints a grand total plus totals grouped by category.

## Requirements

- Python 3.8 or newer (standard library only; no third-party packages).
- A UTF-8 CSV file with the required columns `date`, `category`, `description`, and `amount`.

## Setup and usage

No installation is required. From the repository root:

```bash
python engineering_milestone/expense_report.py engineering_milestone/sample_expenses.csv
```

Or from this directory:

```bash
python expense_report.py sample_expenses.csv
```

The CLI accepts exactly one CSV path. It prints a formatted report and exits with status `0` on success. Invalid input produces an explanatory message on stderr and a nonzero exit status (`1` for invalid input or file errors; `2` for incorrect command-line arguments).

## CSV format

The header must contain each required column exactly once. Additional columns are permitted and ignored. Column order does not matter.

| Column | Meaning | Validation |
|---|---|---|
| `date` | Expense date | Required; strict `YYYY-MM-DD` calendar date |
| `category` | Expense category | Required; cannot be blank |
| `description` | Expense description | Required; cannot be blank |
| `amount` | Expense amount | Required; finite decimal number; zero is allowed; negative values are rejected |

Each data row must have the same number of fields as the header. Blank rows are ignored. Quoted CSV fields, including descriptions containing commas or line breaks, are supported.

## Example output

Running the command against `sample_expenses.csv` produces:

```text
Expense Report
========================================
Transactions: 18

Totals by category:
  Travel                     841.90
  Meals                      194.90
  Software                   463.99
  Office Supplies            272.89
  Training                   649.00
----------------------------------------
  TOTAL                     2422.68
```

## Validation and errors

The program rejects empty files, files without expense rows, missing or duplicate required headers, invalid dates, blank required text fields, malformed rows, non-numeric or non-finite amounts, negative amounts, and unreadable or missing files.

## Running tests

Run the standard-library `unittest` suite from the repository root:

```bash
python engineering_milestone/test_expense_report.py
```

Or from this directory:

```bash
python test_expense_report.py
```

The tests use temporary CSV files and cover exact grand/category totals, zero amounts, extra columns, multiline CSV fields, empty and header-only files, missing and duplicate headers, invalid dates and amounts, negative and non-finite amounts, malformed rows, blank required fields, missing files, and command-line usage errors.

## Project layout

```text
engineering_milestone/
├── expense_report.py
├── test_expense_report.py
├── sample_expenses.csv
└── README.md
```
