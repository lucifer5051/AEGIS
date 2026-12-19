---
name: make-word-doc
description: Create a formatted Word (.docx) document in SAGE's output folder using python-docx via make_docx.
---

# Make Word Document

## Tools
- `make_docx` (or `generate_file` with `format="docx"`)

## Risk
- **MEDIUM** (writes a new local file; never overwrites existing files).

## Verification Check
- Confirm the `.docx` file exists, is non-empty, and opens cleanly as a valid ZIP/DOCX archive.

## Worked Example
User: "Write a meeting agenda as a Word doc."
1. Structure `title` and `sections` (Objectives, Agenda Items, Action Owners).
2. Call `make_docx` with `meeting_agenda.docx`.
3. Confirm the created path and report the filename to the user.
