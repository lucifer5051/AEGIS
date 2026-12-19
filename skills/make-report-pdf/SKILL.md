---
name: make-report-pdf
description: Create a formatted PDF report in SAGE's output folder using reportlab via make_pdf.
---

# Make Report PDF

## Tools
- `make_pdf` (or `generate_file` with `format="pdf"`)
- `document.read` (optional, to inspect source material first)

## Risk
- **MEDIUM** (writes a new local file; never overwrites existing files).

## Verification Check
- Confirm the output path exists, has `.pdf` extension, non-zero byte size, and starts with `%PDF-`.
- Re-open with `document.read` if the user asks to verify content.

## Worked Example
User: "Make a 1-page PDF summary of Q1 sales milestones."
1. Draft structured sections: `title`, `sections` with `heading`, `paragraphs`, and `bullets`.
2. Call `make_pdf` with a unique filename such as `q1_sales_summary.pdf`.
3. Verify the returned file path exists and share the download link.
