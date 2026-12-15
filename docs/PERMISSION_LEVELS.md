# Permission Levels (Prompt 28 Phase 3.1)

SAGE used to expose the Trust Core autonomy tiers (`STRICT_MANUAL`, `SAFE_BOUNDED`,
`SUPERVISED`, `FULL_BOUNDED`) directly. That is precise but hard to reason about at
speed. This adds one owner-facing number, L1-L4, mapped **only** onto the existing
tiers. `src/trust/` is not modified: the level merely calls the public
`PolicyEngine.set_autonomy_tier()`.

## The four levels

| Level | Name | Trust tier | Runs without asking | Still asks |
| --- | --- | --- | --- | --- |
| L1 | Read-only | SAFE_BOUNDED | read-only actions | anything that changes state |
| L2 | Ask first (default) | STRICT_MANUAL | nothing | every mutation |
| L3 | Trusted workspace | SUPERVISED | LOW + MEDIUM (file writes, document creation, desktop typing) | HIGH, CRITICAL |
| L4 | Full automation | FULL_BOUNDED | LOW + MEDIUM + HIGH | CRITICAL (`email_send`, deletes, code execution) |

L4 is shown with an explicit warning line, and switching to it requires the owner to
type the level name (`FULL_AUTOMATION`). CRITICAL actions are never silent, at any
level - that is the deterministic gate, not a setting.

## Where the level lives

`<sage data dir>/permission_level.json` (`default_level` = 2). It is the source of
truth; on startup `src/runtime.py` applies it over the configured tier when the file
exists. Delete the file to fall back to `sage.yaml`'s `autonomy_profile.tier`.

## How to use it

```
sage level           # show current level and the table
sage level 3         # set L3
sage level 4         # refuses without interactive confirmation
sage level 4 --yes   # skip the typed confirmation (scripted use)
```

In chat (communication gateway, and the WhatsApp/Telegram owner commands):

```
/level               # show current level and the table
/level 3             # set L3
/level 4 FULL_AUTOMATION
```

Every WhatsApp draft approval card ends with a `Permission: L<n> <name> (<tier>)`
line, so the owner always sees which level is active at the moment of approval.

## Reasoning effort carries the same honesty

`reasoning_effort` (`low` | `medium` | `high`, default `low`) lives in the effective
config under `autonomy_profile.metadata`. It enables the bounded test-time loop in
`src/agent/reasoning.py`: a plan, a cheap check after each action, and a VERIFY pass
before the final answer - capped by a model-call budget (default 24). It is
agent-level test-time compute; it does not change the model's architecture, and when
a helper call fails the loop degrades to "no opinion" instead of inventing one.

## What is verified

- `tests/test_prompt28_permissions.py` - level mapping, saving/loading, L4 typed
  confirmation, table content, and that `apply_level_to_authority` drives a real
  policy engine's tier.
- `tests/test_prompt28_reasoning.py` - the bounded loop: budget enforcement, plan /
  check / verify JSON parsing, and graceful degradation on provider failure.
