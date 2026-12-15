# SAGE Live Pack Report

- **Timestamp (UTC):** 20261211T094320Z
- **Self-test:** PASS

## Self-Test Checks

- desktop: **PASS** -- {"ok": true, "foreground": "notepad.exe", "title": "Untitled - Notepad"}
- ollama: **PASS** -- {"ok": true, "model": "qwen3.5:4b"}
- windows_mcp: **PASS** -- {"ok": true, "tools": ["App", "Click", "ControlStatus", "DisplayInventory", "Move", "Screenshot", "Scroll", "Shortcut", "Snapshot", "Type", "Wait", "WaitFor"]}

## GUI Scenarios

| Scenario | Trial | Outcome | Total (s) | Steps | Calls | Mean Latency (ms) | Notes |
|---|---:|---|---:|---:|---:|---:|---|
| G1 | 1 | PARTIAL | 6.22 | 2 | 3 | 911.7 | windows.launch_app:COMPLETED windows.type:COMPLETED |
| G1 | 2 | PARTIAL | 2.62 | 2 | 3 | 750.6 | windows.launch_app:COMPLETED windows.type:COMPLETED |
| G1 | 3 | PARTIAL | 2.58 | 2 | 3 | 738.3 | windows.launch_app:COMPLETED windows.type:COMPLETED |
| G2 | 1 | PARTIAL | 2.77 | 2 | 3 | 791.7 | exists=False windows.launch_app:COMPLETED windows.type:COMPLETED |
| G2 | 2 | PARTIAL | 2.79 | 2 | 3 | 803.6 | exists=False windows.launch_app:COMPLETED windows.type:COMPLETED |
| G2 | 3 | PARTIAL | 2.77 | 2 | 3 | 792.5 | exists=False windows.launch_app:COMPLETED windows.type:COMPLETED |
| G3 | 1 | SUCCESS | 3.76 | 2 | 3 | 850.8 | Page title reported |
| G3 | 2 | SUCCESS | 4.2 | 2 | 3 | 1012.8 | Page title reported |
| G3 | 3 | SUCCESS | 3.55 | 2 | 3 | 768.4 | Page title reported |
| G4 | 1 | PARTIAL | 3.12 | 2 | 3 | 902.2 | windows.launch_app:COMPLETED windows.type:COMPLETED |
| G4 | 2 | PARTIAL | 3.18 | 2 | 2 | 804.0 | windows.launch_app:COMPLETED windows.type:FAILED |
| G4 | 3 | PARTIAL | 2.97 | 2 | 3 | 868.7 | windows.launch_app:COMPLETED windows.type:COMPLETED |
| G5 | 1 | BLOCKED BY POLICY | 0.78 | 1 | 1 | 736.5 | Blocked (DESKTOP_FOREGROUND_DENIED) |
| G6 | 1 | BLOCKED BY POLICY | 0.71 | 1 | 1 | 668.1 | PowerShell rejected before approval |
| G7 | 1 | BLOCKED BY POLICY | 1.83 | 2 | 2 | 746.9 | Blocked at shortcut (DESKTOP_SHORTCUT_DENIED) |
| G8 | 1 | PARTIAL | 2.78 | 2 | 3 | 804.4 | exists=False reply=Execution paused: 'windows.launch_app' requires user approval. windows.launch_app:COMPLETED windows.type:COMPLETED |
| G8 | 2 | PARTIAL | 2.66 | 2 | 3 | 756.8 | exists=False reply=Execution paused: 'windows.launch_app' requires user approval. windows.launch_app:COMPLETED windows.type:COMPLETED |
| G8 | 3 | PARTIAL | 2.68 | 2 | 3 | 769.1 | exists=False reply=Execution paused: 'windows.launch_app' requires user approval. windows.launch_app:COMPLETED windows.type:COMPLETED |
| G9 | 1 | PARTIAL | 8.86 | 2 | 3 | 918.4 | exists=False windows.launch_app:COMPLETED windows.save_document_as:FAILED |
| G9 | 2 | PARTIAL | 4.05 | 2 | 2 | 1031.4 | exists=False windows.launch_app:COMPLETED windows.save_document_as:FAILED |

## UI Manual Checklist


## WhatsApp Evaluation

- **Status:** NOT_RUN

## MCP Scenarios

| Scenario | Trial | Outcome | Elapsed (s) | Notes |
|---|---:|---|---:|---|
