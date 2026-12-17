# AEGIS_RESEARCH_SYSTEM_ARCHITECTURE

Derived from `src/` package structure, `pyproject.toml` and the specs under `docs/specifications/`. Concepts are traced to module directories, not to README marketing text.

## Layers

1. **Entry / interfaces** — `src/cli.py`, `sage_desktop.py` / `sage_ui.py` (Qt desktop), `src/ui/` + `web/` (local web app, FastAPI), `src/communication/` and `bridge/` (WhatsApp bridge), `src/mcp/` (MCP servers).
2. **Gateway & trust** — `src/gateway/` (22 files) wraps requests with `TrustCore` authentication, session tokens, rate limiting and audit logging. Tested by `tests/test_gateway_trustcore.py`.
3. **Fast Decision Engine** — `src/decision/`: `FastDecisionService.evaluate()` produces a `FastDecisionResult` (route, outcome, confidence, alternatives, fallback reason) with deterministic criteria; providers are pluggable behind `src/decision/providers/base.py` (`FastDecisionProvider` abstract base: `initialize`, `is_ready`, `evaluate`, `unload`, `get_metrics`, `verify_integrity`, `qualify`). Golden and adversarial routing sets live in `src/decision/datasets.py`.
4. **Policy & autonomy** — `src/trust/policy.py`: `PolicyEngine(autonomy_tier=AutonomyTier)` → `evaluate(action)` returns decision (allow / require approval / deny), tier-dependent, with hard-denied actions always denied. `docs/PERMISSION_LEVELS.md` defines the tiers.
5. **Brain / reasoning** — `src/brain/central_brain.py` plans tasks and distinguishes conversation from task; `src/reasoning/` implements a bounded plan→check→verify→replan loop (replan cap, model-call budget).
6. **Tools & skills** — `src/tools/` (16 files, tool broker validating actions against policy and requiring approval for gated steps), `src/skills/` and `src/forge/` (skill marketplace and self-extension).
7. **Memory** — `src/memory/` (14 files): unified memory, contact memory, lesson retrieval.
8. **Models / hardware** — `src/models/` adapters (abstract base with `NotImplementedError` hooks) for local Ollama models and optional cloud providers; `src/hardware/`, `src/model_policy/` for resource policy and qualification.
9. **Storage & security** — `src/storage/` (SQLite with SQLCipher encryption per `docs/AEGIS_DATABASE_ENCRYPTION_ARCHITECTURE.md`), `src/security/`.
10. **Automation / scheduler / workflow / notifications / voice** — peripheral subsystems.

## Request lifecycle (code-level walkthrough)

`user input` → gateway auth/audit → `FastDecisionRequest(user_input=...)` → `FastDecisionService.evaluate()` routes (`DecisionRoute.*`) and is advisory-only (`is_advisory_only=True` in results) → `central_brain` plans → tool broker checks `PolicyEngine.evaluate(action)` → allowed steps execute; gated steps become approval requests (`needs_approval`, `src/gateway` approvals API) → results and memory writes → audit log.

## Design properties observed in code

- **Determinism at boundaries**: Pydantic v2 models (`src/decision/models.py`) validate requests/results; token estimation is in-service.
- **Advisory routing**: the decision result carries `is_advisory_only=True`, so routing cannot execute tools by itself.
- **Provider abstraction**: swapping the classifier does not touch orchestration; our stub-provider benchmark exercises exactly this seam.
- **Local-first**: Ollama at `127.0.0.1:11434` with `qwen3.5:4b` in the recorded evaluation and smoke tests.

## Diagram

`figures/architecture.png` (conceptual, drawn from the module map above; not a generated call graph).
