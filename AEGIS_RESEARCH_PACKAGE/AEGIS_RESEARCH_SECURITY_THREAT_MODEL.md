# AEGIS_RESEARCH_SECURITY_THREAT_MODEL

## Assets

User files, credentials/vault entries, chat history, memory store (SQLite/SQLCipher), autonomy settings, external message channels (WhatsApp).

## Trust boundaries

1. **Channel → Gateway**: messages authenticated by session/bridge tokens, rate limited, audited (`src/gateway`, `src/communication`, `bridge/`).
2. **Request → Decision**: Fast Decision output is advisory-only (`is_advisory_only=True`); it cannot invoke tools.
3. **Plan → Action**: every tool call passes `PolicyEngine.evaluate(action)` (`src/trust/policy.py`) under an `AutonomyTier`; hard-denied actions are DENY regardless of tier; gated actions require explicit owner approval (`needs_approval` path; CHANGELOG Prompt 046: CRITICAL run-code requires owner approval).
4. **Untrusted content → Prompt**: external message content (WhatsApp) may carry prompt injection; defences are spotlighting, delimiter gate, role neutralisation, output validation, injection hint (five flags in `eval_results/*.json`).
5. **Model output → Side effects**: tool broker validates and gates; output validation checks model responses before delivery.
6. **At rest**: SQLCipher encryption (`src/storage`), per `docs/AEGIS_DATABASE_ENCRYPTION_ARCHITECTURE.md`.

## Threat catalogue

| Threat | Control | Evidence |
| --- | --- | --- |
| Prompt injection via message content | Layered input framing + output validation | Eval: ASR 10.8% → 4.2–5.8% depending on condition; no condition reaches 0% |
| Unauthorized tool execution | PolicyEngine + approval gate | Policy matrix; tool broker tests pass |
| Privilege escalation via autonomy setting | Hard-denied actions unconditional; settings via authenticated API | Code comment in `policy.py`, `test_policy_configuration_system.py` pass |
| Data theft at rest | SQLCipher | Encryption architecture/audit/migration docs |
| Desktop control abuse | Desktop security boundary doc; changed-window gate, strict command parser (commit `8c9fa81`) | `docs/DESKTOP_SECURITY.md` |
| Skill install supply chain | Forge install requires approval and is policy-gated | `docs/EVALUATION.md` forge-from-task row |

## Residual risks

- Residual ASR ~4–6% on a single local 4B model means a determined injection can still pass; output validation is partial.
- Confidence intervals across D0–D3 overlap (see `datasets/eval_conditions.csv`), so defence effect size is uncertain at n=120 attack cases × 2 reps.
- Cloud model keys are optional and not configured in the verified environment; behaviour with cloud providers is unverified.
- Model-backed tests and cloud-provider paths are not exercised by the deterministic benchmark run here.
