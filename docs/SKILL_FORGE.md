# SAGE Skill Forge MVP (Experimental)

Skill Forge (`src/forge/`) lets SAGE offer to build a small, pure-function Python tool when `Supervisor` encounters a `CapabilityGap` (no existing tool matches the user's request) and `forge.enabled` is true.

## Purpose & Flow

1. **Trigger**: `Supervisor` detects `CapabilityGap` and appends: `"I can try to build a small tool for this. Build it? [y/N]"`.
2. **Explicit Opt-In**: Skill Forge never runs automatically. The user must click **Build Tool** in the UI or answer `y` in `python -m src.cli demo`.
3. **Synthesis Loop (`src/forge/forge.py`)**: Up to 3 attempts via `ModelGateway` (`LOCAL_ONLY`, thinking off), grounded with existing tool names/descriptions and local `research_query` hits. Each attempt produces a flat JSON `ForgeSpec` (`src/forge/spec.py`).
4. **Static AST Validation (`src/forge/validator.py`)**: Every candidate must pass fail-closed AST rules before any execution.
5. **Sandbox Test Run (`src/forge/sandbox.py`)**: All `test_cases` (1..8) run in `python -I -c <runner>` with a scrubbed environment, temporary `cwd`, 10 s process-tree timeout, and 20 KB output cap.
6. **Approval-Gated Installation (`forge_install`)**: `SageApplication.start_forge_install` submits a `CRITICAL`-risk `forge_install` step through `Supervisor` -> `ToolBroker` -> `ApprovalStore`. The approval preview shows the skill name, description, validation status, test summary, and the first 800 characters of `skill.py`.
7. **Persistence & Execution (`src/forge/store.py`)**: Only after approval are `skill.py` and `manifest.json` written under `<data>/forged_skills/<name>/`. Before every invocation (and on `SageApplication.start()`), the store verifies the SHA-256 checksum and re-runs AST validation.

Manage installed forged skills from the CLI:

```powershell
python -m src.cli forge list
python -m src.cli forge show <name>
python -m src.cli forge remove <name>
```

## What It Can and Cannot Do

- **Can**: Pure data transformations (`run(args: dict) -> dict`) over text, numbers, lists, and JSON-like structures using 20 safe stdlib modules (`json`, `re`, `math`, `datetime`, `string`, `textwrap`, `itertools`, `collections`, `statistics`, `csv`, `io`, `decimal`, `fractions`, `unicodedata`, `base64`, `hashlib`, `html`, `difflib`, `functools`, `operator`).
- **Cannot**: Access files, network, subprocesses, registry, environment variables, or other tools. File I/O remains with audited `file_read` / `file_write` tools.

## Safety Design

- **Pure-function constraint** + **Static AST validator** (`FORGE_IMPORT`, `FORGE_CALL`, `FORGE_DUNDER`, `FORGE_TOPLEVEL`, `FORGE_ENTRY`, `FORGE_GLOBAL`, `FORGE_LENGTH`, `FORGE_AST_LIMIT`, `FORGE_SYNTAX`).
- **Sandbox (`src/forge/sandbox.py`)**: **Defence in depth ONLY, not a standalone security boundary**; owner approval with code on screen and static AST validation are the primary controls.
- **Checksum & Rate Limit**: SHA-256 verified before every run; max 3 forge requests per hour; forged code never appears in logs or audit rows.

## Honest Limits & Related Work

- Small local 4B models (`qwen3.5:4b`) may fail to synthesize valid specs on complex tasks within 3 attempts.
- No web research is performed during forging in this version (local `research_query` only).
- Inspired by programmatic skill libraries and tool-maker loops in [VOYAGER, LATM, and Hermes Agent](RELATED_WORK.md) (see `docs/RELATED_WORK.md` for citations and verification notes).
