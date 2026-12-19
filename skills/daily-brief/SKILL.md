---
name: daily-brief
description: Produce a short daily brief from unread mail (read-only), today's calendar, and recent downloads, with drafts that are never sent without approval.
---

# Daily Brief

## Tools
- Read-only mail search/read MCP tools (when enabled)
- Read-only calendar list events MCP tool (when enabled)
- `file_list` (recent downloads inside allowed folders)

## Risk
- **LOW** for reading mail, calendar, and file listings.
- **CRITICAL** for sending any email or message — always requires explicit user approval and is NEVER auto-sent.

## Verification Check
- Report which sources were checked vs unavailable (never fabricate mail or events when a connector is disabled).
- Keep the brief concise: Priorities, Today's Schedule, Recent Downloads, Suggested Drafts (unsent).

## Worked Example
User: "What needs me today?"
1. Call the daily brief builder to collect unread mail, today's events, and recent downloads.
2. Return one compact summary with optional suggested replies clearly marked "Draft — not sent".
