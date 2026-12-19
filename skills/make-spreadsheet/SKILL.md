---
name: make-spreadsheet
description: Create a structured Excel (.xlsx) workbook in SAGE's output folder using openpyxl via make_xlsx.
---

# Make Spreadsheet

## Tools
- `make_xlsx` (or `generate_file` with `format="xlsx"`)
- `make_csv` (only if the user explicitly asks for CSV)

## Risk
- **MEDIUM** (writes a new local file; never overwrites existing files).

## Verification Check
- Confirm the `.xlsx` file exists, is non-empty, and parses with expected header columns and row count.

## Worked Example
User: "Create an Excel tracker for 5 project tasks with owner and status."
1. Build a `table` section with `headers: ["Task", "Owner", "Status"]` and the 5 rows.
2. Call `make_xlsx` with `project_tracker.xlsx`.
3. Verify row count matches and return the file link.
