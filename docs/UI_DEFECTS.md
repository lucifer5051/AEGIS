# UI defects sweep — round 3

Checks run against the built web UI on the live local server (Edge via the repo Playwright harness).

## Fixed and verified in the real UI

| Area | Defect | Status | Evidence |
|------|--------|--------|----------|
| Settings modal | Content taller than the panel was clipped instead of scrolling | Fixed (`aca3cf6`) | `web/tests/e2e/round3.spec.ts` settings scroll test |
| Session token | `?token=` stayed in the address bar and survived reload | Fixed (`a1f8c50`) | `round3.spec.ts` address bar test |
| Approvals | New approval card could appear off-screen in a long thread with no pinned action | Fixed (`cd8a560`) | `ChatView.test.tsx` 9/9; approval-pin probe |
| Permissions | No owner-facing permission level control | Fixed (`d4fbaf9`) | `round3.spec.ts` permissions tab test |

## Open / not swept in this round

- Full desktop Playwright suite (`web/tests/e2e/*.spec.ts`) was started as the defect sweep but did not finish within the run budget; only `round3.spec.ts` (3 tests) was run to completion and passed.
- Mobile-width (390px) and tablet-width layout checks were not performed on the current build.
- End-to-end chat task flow (research → PDF download card) was verified at the agent-test level, not through a live model chat.
