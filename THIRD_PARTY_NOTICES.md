# Third-Party Notices

This file lists open-source projects integrated or referenced by SAGE, their licenses, and plainly states whether any code was copied.

| Project | Purpose in SAGE | License | Code Copied? |
|---|---|---|---|
| **MarkItDown** (`microsoft/markitdown`) | Local document-to-Markdown conversion for `document.read` (`markitdown[pdf,docx,pptx,xlsx]`) | MIT | No — installed as a Python dependency via `pyproject.toml`. |
| **Docling** (`docling-project/docling`) | Optional scanned/table-heavy PDF evaluation reference (NOT installed by default) | MIT | No — not installed or copied. |
| **workspace-mcp** (`taylorwilsdon/google_workspace_mcp`) | External stdio MCP connector config for Gmail, Calendar, Drive, Docs, Sheets (read-only by default, disabled by default) | MIT | No — configured as an external MCP server only. |
| **MCP Reference Servers** (`modelcontextprotocol/servers`: Filesystem, Fetch, Memory, Time) | External stdio MCP connector configs in `config/mcp_servers.example.json` (disabled by default; archived Google Drive, GitHub, Slack servers excluded) | MIT | No — configured as external MCP servers only. |
| **Agent Skills specification** (`agentskills.io`) | Folder + `SKILL.md` YAML frontmatter layout used in `skills/` | Open specification | No — all 8 SAGE skills in `skills/*/SKILL.md` are original SAGE text; no Anthropic source-available `docx`/`pdf`/`pptx`/`xlsx` skills were copied. |
| **OpenUltron** | Desktop control architecture reference | MIT (see upstream repo) | No — architectural reference only. |
| **Parachuting** | Desktop control / UI automation reference | MIT (see upstream repo) | No — architectural reference only. |
| **python-docx / openpyxl / python-pptx / reportlab** | Local Office and PDF generation dependencies | MIT / MIT / MIT / BSD-3-Clause | No — installed as Python dependencies. |
