# Expense Report CLI

A small, dependency-free Python command-line tool that reads an expense CSV file,
validates it, and prints the total expenses plus totals grouped by category.

## Requirements

- Python 3.8 or newer (standard library only — no third-party packages).
- A CSV file containing the four required columns: `date`, `category`, `description`, `amount`.

## Setup

No installation is required. Clone or copy the `engineering_milestone/` directory
and run the script directly with Python:

```bash
cd engineering_milestone
python expense_report.py sample_expenses.csv
```

## Usage

```bash
python expense_report.py <path-to-csv-file>
```

- The CSV path is supplied as the single command-line argument.
- On success, the script prints the total expenses and a per-category breakdown,
then exits with status `0`.
- On invalid input (missing file, empty file, missing columns, malformed rows,
invalid or negative amounts), the script prints a clear error message to stderr
and exits with a nonzero status.

### Example

```bash
$ python expense_report.py sample_expenses.csv
Total expenses: $1234.56

Totals by category:
  Travel: $800.00
  Meals: $234.56
  Office Supplies: $200.00
```

(Exact figures depend on the contents of the CSV file you pass in.)

## CSV Format

The input file must be a comma-separated file whose header row contains exactly
these four columns (order does not matter, extra columns are ignored):

| Column        | Description                                   |
|---------------|-----------------------------------------------|
| `date`        | Date of the expense (e.g. `2024-01-15`)       |
| `category`    | Expense category (e.g. `Travel`, `Meals`)     |
| `description` | Short free-text description of the expense   |
| `amount`      | Positive numeric amount (e.g. `42.50`)        |

Example file:

```csv
date,category,description,amount
2024-01-15,Travel,Flight to client site,450.00
2024-01-16,Meals,Team lunch,62.75
2024-01-17,Office Supplies,Printer paper,18.99
```

### Validation rules

- The file must exist and be non-empty.
- The header row must contain all four required columns.
- Every data row must have the same number of fields as the header.
- `amount` must parse as a number and must not be negative.
- `category` must not be blank.

## Running the Tests

The test suite uses the standard-library `unittest` module and creates temporary
CSV files, so it does not touch your working directory.

```bash
python test_expense_report.py
```

Or, from the repository root:

```bash
python engineering_milestone/test_expense_report.py
```

The tests cover:

- Valid input and correct totals
- Category totals
- Empty files
- Missing required columns
- Invalid amounts
- Negative amounts
- Malformed rows

## Project Layout

```
engineering_milestone/
├── expense_report.py        # CLI implementation
├── test_expense_report.py   # unittest suite
├── sample_expenses.csv      # Example valid input
└── README.md                # This file
```
