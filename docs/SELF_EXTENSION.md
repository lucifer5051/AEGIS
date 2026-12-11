# Self-Extension (Prompt 28 Phase 5)

SAGE can build small abilities for itself and propose changes to its own
behaviour. It cannot switch either on. Every path ends at a file the owner reads
and approves.

## 1. Forge a skill from a task

```
sage forge-from-task "count the words in a text. inputs: text. output: {'count': int}. example: text='hello brave new world' -> {'count': 4}"
```

What happens, in order:

1. **Brief.** Needs, inputs, output and at least one example. The CLI asks for
   the missing pieces when you run it in a terminal; a task text that already
   contains them skips the questions.
2. **Generate.** The local model writes a JSON spec: `name`, `description`,
   `input_schema`, `code`, `test_cases`. Up to 3 attempts; each failure feeds the
   exact error back to the model (`spec_parse`, `validation`, `sandbox_test`).
3. **Validate.** AST validator: one pure `def run(args: dict) -> dict`, no
   imports of `os`, `subprocess`, `socket`, `open`, no `exec`/`eval`.
4. **Sandbox-test.** The generated tests run in the sandbox, outside the process,
   with a timeout.
5. **needs_approval.** A `forge_install` step is submitted through Trust Core. It
   is denied by policy until the owner approves. Nothing is registered with the
   ToolBroker before that approval.

The CLI prints the generated code, the purity result, the passing test count and
the approval request id. A failed forge prints what it tried for each attempt -
it never installs a half-working skill.

Live check (2026-12-11, qwen3.5:4b):

```
[forge] awaiting_approval: {'attempt': 2, 'name': 'count_words'}
Tool 'forge_install' denied by policy for step 0: ApprovalRequiredError
Skill 'count_words' validated (pure=True) and passed 3 test(s).
Status: needs_approval (request 5d641853-...). Nothing is active yet.
```

## 2. Propose a change

The agent has one tool for this: `propose_change`. It writes
`data/proposals/<id>.md` plus a `.json` sidecar and returns the id. It cannot
approve, and it cannot edit configuration.

```
sage proposals list
sage proposals show <id>
sage proposals approve <id>
sage proposals reject <id>
```

A config proposal carries a patch that is validated **before** the file is
written, against the real pydantic models:

- unknown sections (`{"nope": {}}`) are rejected;
- unknown fields (`{"autonomy_profile": {"not_a_field": 1}}`) are rejected instead
  of being silently ignored by pydantic's `extra="ignore"`;
- bad values (`{"tier": "SIDEWAYS"}`) are rejected;
- friendly tier names (`"SUPERVISED"`, `"TIER_2_SUPERVISED"`) are coerced to the
  enum value so an honest proposal is not lost to formatting.

Approving records the decision in `proposals/applied/<id>.decision.txt` and prints
the exact steps: configuration is written by the owner into `sage.yaml` and takes
effect on the next start; skill proposals point at the approval-gated forge step.
SAGE does not claim a change is live when it is not.

## 3. What is not possible (yet)

- No skill may touch the network, files or processes. If a task needs that, forge
  refuses and the honest answer is to use an existing tool (documents, web
  research, MCP) or connect an integration.
- Proposals cannot change Trust Core's CRITICAL gates, at any permission level.
- `sage proposals approve` never edits `src/` code; it records and guides.

Verified by `tests/test_prompt28_self_extension.py` (7 tests): proposal lifecycle,
validation rejections, tool never approving, forge ending in needs_approval with
no callable skill, and spec-parse errors surfacing as `ForgeSpecError`.
