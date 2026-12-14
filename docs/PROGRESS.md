# SAGE progress — request engine

Last updated: 2026-12-14 (branch `submission-fixes`).

## What every turn now goes through

`src/agent/request_brief.py` turns one user message into a `RequestBrief` before
SAGE decides what to do:

1. **Segment** — the turn is split into parts on sentence punctuation and on
   conjunctions that introduce a new action. Up to twelve parts are kept; the
   tail beyond that is folded into the last one.
2. **Classify** each part into one of eight categories with deterministic rules
   (`question`, `information_lookup`, `create_edit`, `file_operation`,
   `app_web_media`, `external_effect`, `scheduled_task`, `unsupported`), plus a
   confidence value. Text that looks like an injection or SQL statement is
   treated as data to react to, not as an instruction.
3. **Refine** with the local model's JSON answer against a schema, validated
   against the original text: the model may not add, drop or downgrade parts.
   Any failure (no model, nonsense JSON, wrong values) falls back to the rules.
4. **Capability gate** — each part is checked against the live tool registry.
   A category with no tool becomes unavailable with the closest alternative,
   never a raw error.
5. **Clarify** — if a part lacks an essential detail (a target to send to, a
   file, what "it" refers to) SAGE asks exactly one question and runs nothing.
6. **Compose the reply result-first** — completed parts, assumptions, failures
   and the next step, in plain sentences.

`/api/chat/stream` in `src/ui/routes.py` emits a `brief` event with this
structure, asks the one question, refuses unsupported categories with their
alternative, runs up to four parts in order (stopping at the first approval),
answers chat parts, and replaces raw exceptions with plain messages. The chat UI
(`web/src/views/ChatView.tsx`) shows the understood parts and assumptions under
each reply.

## Behaviour corpus

- `tests/data/request_corpus.json` — 99 development cases across eight groups
  (questions, lookups, creation, files, apps, external effects, scheduling,
  vague, hostile, multi-part, references, follow-ups).
- `tests/data/request_held_out.json` — 20 held-out cases, run with
  `SAGE_HELD_OUT=1`.
- `tests/test_request_understanding.py` asserts category, whether SAGE asks, and
  risk — never reply wording.

## Checks and their results (2026-12-14)

| Check | Command | Result |
|---|---|---|
| Behaviour corpus (dev, 99) | `pytest tests/test_request_understanding.py` | 99/99 |
| Held-out (20), first run | `SAGE_HELD_OUT=1 pytest ...` | 16/20 |
| Held-out (20), after four general rule fixes | `SAGE_HELD_OUT=1 pytest ...` | 20/20 (no longer clean) |
| Stream pipeline (6) | `pytest tests/test_chat_stream_pipeline.py` | 6/6 |
| Web API + understanding | `pytest tests/test_web_api.py tests/test_request_understanding.py` | 29 passed, 1 skipped |
| Web build and type check | `cd web && npm run build` | pass |
| Web unit tests | `cd web && npm test` | 15/15 |
| 20 real turns in the running UI | needs Ollama + `Launch_SAGE.bat` | **not run** |
| Whole `tests/` suite | `pytest tests/` | hangs on live-service tests |

The four held-out fixes were general rules, not phrase patches: plural creation
nouns ("slogans"), a creation verb whose object is a script rather than a file,
"the attached contract" being a file the user already provided, and "find … next
month" being a lookup rather than a scheduled task. Because they were made after
seeing the held-out cases, the 20/20 is a regression score, not a clean
generalisation score; a fresh unseen set is needed for that.

## Open items

- Run 20 real turns in the UI (`Launch_SAGE.bat`, Ollama `qwen3.5:4b`) and read
  the understood-parts block at phone and desktop width.
- The whole-suite run needs the live-service tests marked or isolated so it can
  finish offline.
- Untracked debug leftovers from earlier sessions (`.tmp_sse.txt`,
  `livepack_gui_console.txt`, `loop_example.py`) still sit in the repository
  root; they are not part of this work.
