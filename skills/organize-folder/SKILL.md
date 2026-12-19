---
name: organize-folder
description: Inspect a folder with file_list, propose a safe grouping plan, and move files only after approval.
---

# Organize Folder

## Tools
- `file_list` (inspect current filenames and extensions)
- File move/create tools only after explicit user approval (never delete without CRITICAL approval)

## Risk
- **LOW** to list and propose a plan.
- **MEDIUM/HIGH** to move or rename files; **CRITICAL** to delete any file.

## Verification Check
- Re-list the folder after moves to confirm expected file counts match (no files lost).

## Worked Example
User: "Help me organize my Downloads folder by file type."
1. Call `file_list` on the allowed Downloads folder.
2. Group filenames into proposed subfolders (Documents, Spreadsheets, Images, Archives).
3. Present the move plan and ask for approval before moving anything.
