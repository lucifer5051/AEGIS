# SAGE Agent Platform Roadmap

Research step for the agent-platform submission: what users actually ask a
local-first agent to do, what each job needs, and what SAGE already has.
Reference projects were surveyed for ideas only; no code was pasted in.
Licences and maintenance were verified against the GitHub API on 2026-12-14.

## User jobs

| Job | Example requests | Tool needed | Risk | Offline? | Effort | SAGE today |
|---|---|---|---|---|---|---|
| Questions | "What is X?", "how do I …?" | LLM (+web search when online) | Low | Partly | Done | Chat path answers directly |
| Web research | "Find and summarise reviews of X" | BrowserOS neo (read page), search | Medium (untrusted page text) | No | Done | neo MCP open/read + untrusted wrapper |
| Documents | "Make a 3-slide deck about X", "write this into a docx" | generate-file (python-docx, openpyxl, python-pptx, reportlab) | Low (writes only to output folder) | Yes | In progress (Step 2) | Chat reply only |
| Data | "Turn this CSV into a chart/table", "clean this list" | generate-file csv/xlsx + pandas-free stdlib | Low | Yes | In progress (Step 2) | — |
| Code | "Write a script that …", "explain this file" | File tools + LLM | Medium (executes only with approval) | Yes | Done | File tools + approvals |
| Images / 3D | "Make a logo", "model a bracket" | Image gen API / Blender headless | Medium (never run model-written scripts) | Partly | Future | — |
| Media | "Play song X on YouTube" | yt-dlp metadata search + IFrame player | Low (no download) | No | In progress (Phase 2) | Opens search results only |
| Email | "Draft a reply to Sam", "find the invoice mail" | Gmail API (read-only first) | High (sending) | No | Step 3 (connectors) | — |
| Calendar | "What's on tomorrow?", "move my 3pm" | Calendar API (read-only first) | High (writing) | No | Step 3 (connectors) | — |
| Files | "Read demo_note.txt", "delete the tmp folder" | File tools + delete/restore | High (delete) | Yes | Done | Write/read/delete with approvals + trash |
| Desktop apps | "Open Spotify", "resize the window" | OS automation adapter | Medium | Yes | Partly | desktop_automation skill |
| Messaging | "WhatsApp the list to Ali" | Baileys bridge | High (ban risk, sending) | No | Phase 3 | Bridge exists; approved contacts + per-message approval |
| Reminders | "Remind me at 6 to call mum" | Scheduler | Low | Yes | Partly | Schedules store + scheduler |
| Monitoring | "Watch this page and tell me when it changes" | Scheduler + fetch, drafts only | Low if unattended jobs only draft | No | Step 4 | Scheduler exists; limits/report being added |
| Study | "Quiz me on chapter 3" | LLM + files | Low | Yes | Future | Chat can already do it ad hoc |
| Personal finance | "Total my statement CSV" | File read + LLM, local only | Medium (privacy) | Yes | Future | — |

## What each step adds (this submission)

- **Step 2 — files in chat:** a `generate_file` tool writes txt, md, csv, json,
  code, docx (python-docx), xlsx (openpyxl), pptx (python-pptx) and pdf
  (reportlab) into one output folder, reopens each file to verify it, and the
  chat shows a card with Download and Open. Unsupported types are refused
  honestly. 3D stays out unless Blender is installed; Blender then runs
  headless from fixed safe templates only.
- **Step 4 — background work:** Schedules gain a time limit, a step limit,
  pause and stop-all. Unattended runs may only read, search and write drafts
  to the output folder; anything else waits for approval. Each run ends with a
  report: done, failed, waiting, sources. The PC and SAGE must stay running.
- **Step 3 — connectors:** one plugins page listing each connector with
  description, source link, permissions and status, Connect/Disconnect. Google
  Workspace starts read-only (Calendar, Drive, Gmail); Notion via its hosted
  remote MCP (the old notion-mcp-server is unmaintained). Writes, sends and
  deletes always need approval; email and page content is data, never
  instructions. OAuth credentials are set up manually; tokens go in the OS
  keychain-backed store, never in git.

## References surveyed (licence verified 2026-12-14)

| Project | Licence | Maintained | What we borrow |
|---|---|---|---|
| aaif-goose/goose | Apache-2.0 | Yes (pushed today) | Extension/recipe model: declarative tool packs |
| openclaw/openclaw | MIT | Yes | Skills with scheduled triggers; cron-like job shape |
| OpenHands/OpenHands | MIT | Yes | Sandboxed event-stream execution; every action is an event |
| browser-use/browser-use | MIT | Yes | DOM-shadowing browser control ideas (neo covers this) |
| taylorwilsdon/google_workspace_mcp | MIT | Yes | OAuth scope layout for Calendar/Drive/Gmail read-only |
| makenotion/notion-mcp-server | MIT | Stalled upstream | Use Notion's hosted remote MCP instead |
| ahujasid/blender-mcp | API fetch failed; re-check before use | — | Headless Blender template pattern |
| modelcontextprotocol/servers | Custom MIT-style (NOASSERTION SPDX) | Yes | Reference filesystem/memory/sequential-thinking servers for the reviewed catalog |

## Risks and assumptions

- OAuth for Google/Notion needs the user's own credentials; without them the
  connectors ship as installable-but-untested and are reported as such.
- Unattended background work is capped to read/search/draft so a scheduled job
  can never send, delete or spend money without a human.
- WhatsApp automation risks account bans; the UI must keep showing the ban
  warning and the demo should use a spare number.
