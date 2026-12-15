# SAGE Demo Script (demo on 2026-12-13)

Eight minutes, in this order. Every command here was run on 2026-12-11 against
`qwen3.5:4b` on this machine; the quoted output is what it printed.

## Before the owner arrives (2 minutes, do this early)

```bash
cd C:\Users\digvi\OneDrive\Desktop\project\AEGIS-main
ollama list                      # qwen3.5:4b must be listed and the service running
python -m src.cli doctor
python -m src.cli level          # shows the level and the table
python -m src.cli index src docs # builds the local search index
```

`doctor` must show `[OK] model_context: qwen3.5:4b: model limit 262144, configured
num_ctx 4096, effective 4096`. If Ollama is down, the context line says
`model limit unknown` - say so, do not paper over it.

Set the level for the demo, and know the one line that explains it:

```bash
python -m src.cli level 3        # L3 Trusted workspace: LOW+MEDIUM run, HIGH/CRITICAL ask
```

## 1. The gate still wins (60 s)

```bash
python -m src.cli demo
```

Point at the approval step: the model proposed, Trust Core decided, nothing ran
without a yes. One sentence: "L3 changes how many actions run unattended; CRITICAL
actions always ask, at every level."

## 2. It reads its own workspace (90 s)

Ask in chat: *"search the workspace for where email preflight is checked, then read
me the lines."* Expected: `search_workspace` returns ranked chunks with
`path:start-end`, then `read_document`/file read shows the lines. Say the caps out
loud: five results, 3000 characters - a 4B model is never handed the repo.

## 3. It knows what it cannot do (60 s)

Ask: *"post this to Notion."* Expected: an honest gap reply naming Notion, what it
needs (MCP server or API key), and the exact steps, plus the Capabilities screen
showing `Notion - PLANNED` with its setup steps. This is the OpenClaw comparison
moment: generality with a stated edge.

## 4. It builds a small tool for itself (150 s)

```bash
python -m src.cli forge-from-task "count the words in a text. inputs: text (string). output: {'count': int}. example: text='hello brave new world' -> {'count': 4}"
```

Expected (live, 2026-12-11):

```
[forge] attempt: {'attempt': 1, 'max_attempts': 3}
[forge] attempt: {'attempt': 2, 'max_attempts': 3}
[forge] validating: {'attempt': 2, 'name': 'count_words'}
Skill 'count_words' validated (pure=True) and passed 3 test(s).
Tool 'forge_install' denied by policy for step 0: ApprovalRequiredError
```

Say: the skill is pure (no files, network or processes), its own tests ran in the
sandbox, and it is *not active* until the owner approves. If the model fails three
attempts, show the failure - it prints what it tried each time and installs nothing.

## 5. It proposes, you decide (90 s)

```bash
python -m src.cli proposals list
python -m src.cli proposals show <id>
python -m src.cli proposals approve <id>
```

The approval prints the steps that still need doing; SAGE never claims a change is
live when it is not. Then open the desktop UI (`Launch_SAGE.bat`) and show the
Setup screen: real model limit, `num_ctx`, level buttons, integration readiness.
Status bar bottom right shows `L3 Trusted workspace - SUPERVISED`.

## 6. Close with the honest line (30 s)

"Anything it could not do, it said so, named what was missing, and told you how to
connect it. Everything in the README table is backed by a test or a dated live run."

## Known rough edges to avoid on stage

- Do not demo `sage level 4` from the desktop UI: it deliberately routes to the
  typed-confirmation terminal flow.
- Do not demo WhatsApp with a real account; the bridge has never been tested live.
- Desktop GUI automation (`windows.*`) is still experimental - skip it.
- First forge attempt usually fails spec parsing on a 4B model and succeeds on retry;
  that is the designed retry loop, not a crash.
