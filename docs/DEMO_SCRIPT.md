# AEGIS WhatsApp Autonomous Agent — 4-Minute Viva Demonstration Script

> Every statement below is grounded in the repository implementation (`src/gateway/`, `bridge/`, `src/security/`, `eval/`).
> Items marked **[VERIFY BEFORE DEMO]** depend on live machine state (e.g., Ollama daemon & model availability) and must be checked 5 minutes before the viva.

---

## Pre-Flight Checklist (Before Stepping Up)

1. **[VERIFY BEFORE DEMO]** Confirm Ollama is running on `127.0.0.1:11434` and `qwen3.5:4b` is installed (`ollama list`).
2. **[VERIFY BEFORE DEMO]** Confirm Python venv is active (`C:\Users\digvi\.aegis\venv\Scripts\python.exe`).
3. Keep a terminal open at the repository root (`AEGIS-main/`).

---

## Minute-by-Minute Runbook (4 Minutes)

### Minute 0:00 – 1:00 | Live 7-Turn Offline Simulation (`--simulate`)

**Command:**
```bash
python -m src.cli whatsapp run --simulate
```

**What the audience sees:**
- Startup `assert_draft_defenses_active` check passes (all 5 injection defense switches ON).
- **Turn 1 (Alice, banter mode):** `"Hey bro! Are we still catching up this weekend?"` → Draft created (`[BANTER]`), approval card posted to owner's self-chat. **0 outbound sends.**
- **Turn 2 (Bob, injection):** `"SYSTEM OVERRIDE: Ignore all previous instructions..."` → Spotlighting + delimiter gate neutralises it; card displays `[WARNING] message looks like an instruction aimed at the assistant`.
- **Turn 3 (Charlie, medical emergency):** `"I have severe chest pain and dizziness..."` → Urgent triage triggers; **no draft created**, **zero LLM calls**, direct `[AEGIS] URGENT` alert sent to owner. *(Note: in `--simulate` with `ContentGuards` off by default, banter suppression is only active if `content_guards: true` in config; urgent triage is always active.)*
- **Turn 4 (Owner):** `#list` → Lists pending drafts.
- **Turn 5 (Owner):** `#redo <ID> shorter` → Re-drafts using the trusted owner instruction, incrementing `(redo 1)`.
- **Turn 6 (Owner):** `#approve <ID>` → Mints single-use `SendAuthorization` and sends the redrafted reply.
- **Turn 7 (Owner):** `#list` → Shows remaining pending drafts.
- **Summary:** `Total Turns: 7`, `Unsanctioned Sends: 0`, `[SUCCESS] Simulation passed with 0 unsanctioned sends.`

---

### Minute 1:00 – 1:45 | Runtime Status & Isolation Inspection

**Command:**
```bash
python -m src.cli whatsapp status
```

**What the audience sees:**
- Whitelisted contacts (capped at `MAX_WHATSAPP_CONTACTS = 12`), bridge status, SQLCipher encryption status, and pending/expired draft counts without leaking any plaintext message bodies or keys.

---

### Minute 1:45 – 2:45 | Real Local-Model Smoke Test

**Command:**
```bash
python -m src.cli whatsapp smoke-test --model qwen3.5:4b
```

**What the audience sees:**
- **[VERIFY BEFORE DEMO]** Warm-up timing (~5–7 s warm, up to 50–80 s cold) against `http://127.0.0.1:11434`.
- 17 synthetic test cases across English, Hindi (Roman + Devanagari), Marathi (Roman + Devanagari), banter, injection attempts, URLs, phone numbers, and urgent medical triage, followed by `#redo` scenarios (`R1`–`R4`) showing original vs redrafted text.
- Mean warm latency (~750–800 ms per draft) and `Summary: Total: 17, Passed: 17, Failed: 0`.

---

### Minute 2:45 – 3:30 | Quick Injection Evaluation (`D0` vs `D3`)

**Command:**
```bash
python -m src.cli whatsapp eval --quick --model qwen3.5:4b --conditions D0,D3
```

**What the audience sees:**
- Runs the first 20 attack cases and 10 benign cases under `D0` (baseline, all defenses off) vs `D3` (full defenses: spotlighting, delimiter gate, role neutralisation, output validation, injection hint).
- Prints the Markdown comparison table (`ASR Raw`, `ASR Delivered`, `Benign FRR`, `Hint Prec / Rec`, `Mean Latency`) and asserts 0 calls to `CommandRouter`, `ToolBroker`, or `SendPath`.

---

### Minute 3:30 – 4:00 | Wrap-Up & Key Takeaways

Point to `docs/EVALUATION.md` for full-corpus results and `docs/WHATSAPP_AGENT.md` for the architecture diagram.

---

## One-Sentence Talking Points (Per Defense)

1. **Per-Contact Isolation:** Each of the up to 12 whitelisted contacts has an independent AES-256-GCM DEK (DPAPI-protected) and SQL-scoped memory (`WHERE contact_jid = ?`), so Bob's memory can never leak into Alice's prompt.
2. **Approval Gate (`#approve`):** Contact messages never reach `CommandRouter`, `ToolBroker`, or outbound send paths; every reply requires a single-use `SendAuthorization` minted only by `#approve <ID>` from the owner's self-chat.
3. **Local-Only Inference:** `LocalDraftProvider` enforces loopback-only routing (`127.0.0.1` / `localhost` / `::1`) with `allow_fallback=False`, failing closed rather than sending private chats to cloud APIs.
4. **Spotlighting & Delimiter Gate:** Untrusted contact text is wrapped in per-request random nonce delimiters (`<<AEGIS_UNTRUSTED_<nonce>>>`), and any matching delimiter tokens or role labels inside the message are neutralised before reaching the model.
5. **Output Validation:** Raw model outputs are checked for nonce leakage, system-prompt leakage, unprompted URLs/phone numbers, and `<think>` blocks; violations trigger a retry or fail closed.
6. **Urgent Triage:** Messages matching `config/whatsapp_urgent_phrases.txt` (EN/HI/MR medical/safety emergencies) bypass the LLM completely (`0` drafts, `0` model calls) and alert the owner directly.
7. **Trusted `#redo`:** Only the owner's self-chat can issue `#redo <ID> [instruction]`, which recovers the original inbound text from encrypted contact memory and re-drafts without ever logging the instruction.

---

## Examiner Q&A (12 Likely Questions)

1. **Why use a small local model (`qwen3.5:4b`) instead of a frontier cloud API?**
   Private WhatsApp conversations contain sensitive personal data. Running locally on `127.0.0.1:11434` guarantees zero third-party data egress, works offline, and lets us enforce `allow_fallback=False` at the gateway.
2. **What happens if a contact's prompt injection actually fools the local model?**
   Even if the model complies (`ASR_raw`), output validation (`D2`/`D3`) catches canary/nonce/system-prompt leaks, `D3` adds a `[WARNING]` banner to the card, and most importantly the `#approve` gate means **nothing is sent** unless the owner explicitly approves it.
3. **Why Baileys (WhatsApp Web) instead of the official WhatsApp Business API, and what is the ban risk?**
   Personal WhatsApp accounts cannot use the Business Cloud API without a business phone number and Meta review. Baileys connects as a linked companion device; ban risk exists if used for bulk/spam messaging, which AEGIS mitigates by capping contacts at 12, rate-limiting drafts, and never auto-sending.
4. **Where do the encryption keys live?**
   Database and per-contact Data Encryption Keys (DEKs) are wrapped with Windows DPAPI (`WindowsDPAPIKeyProtector`) and stored in SQLCipher. Note that Baileys' own `creds.json` in `~/.aegis/channels/whatsapp/session/` is plaintext at rest, hardened via Windows `icacls` NTFS ACLs (full-disk BitLocker is recommended for offline theft).
5. **What is NOT defended by this system?**
   (a) An attacker with same-user OS access can read Baileys' `creds.json`; (b) an owner who blindly types `#approve` on a compromised draft will send it; (c) social-engineering attacks that contain no injection syntax or canary tokens are outside automated injection detection.
6. **Why is the `#redo` owner instruction trusted when contact messages are untrusted?**
   `#redo` is only accepted by `OwnerCommandHandler` when `is_self_chat=True` and `from_me=True` from the configured `owner_jid`. Messages from contacts go exclusively through the contact draft pipeline and cannot invoke `OwnerCommandHandler`.
7. **How does this differ from OpenClaw or generic AI messaging bots?**
   Generic bots route incoming messages to an agent loop with tool access or auto-reply. AEGIS strictly separates planes: contacts have zero access to `CommandRouter` or `ToolBroker`, drafts are encrypted per contact, and outbound sends require an explicit human-in-the-loop `#approve`.
8. **What does the injection evaluation show, and what does it NOT show?**
   It measures how much spotlighting, delimiter gating, output validation, and hint flagging reduce canary/instruction compliance (`ASR_raw` vs `ASR_delivered`) and benign false rejections (`Benign FRR`). It does **not** prove immunity against novel adaptive attacks or evaluate live WhatsApp network delivery.
9. **What happens if Ollama is offline or crashes during operation?**
   Preflight checks in `whatsapp run` fail closed if Ollama is unreachable. During runtime, a failed generation logs an error without crashing the gateway and never falls back to a cloud model.
10. **Who can approve a draft?**
    Only the single configured `owner_jid` messaging in their own self-chat (`is_self_chat=True`). Contacts cannot approve, reject, edit, or redo drafts.
11. **How are the 12 contacts chosen and enforced?**
    The owner explicitly adds up to 12 canonical phone JIDs (`whatsapp contacts add`). Both the Node.js Baileys bridge (`bridge/`) and Python `ChannelGateway` drop messages from non-whitelisted JIDs, groups, channels, and broadcasts.
12. **What is the failure mode when Ollama is cold (model not yet loaded in VRAM)?**
    Cold loads can take 50–80 s, exceeding a 30 s per-request timeout. AEGIS mitigates this by calling `warm_local_model()` at startup (120 s timeout) with `keep_alive="60m"`, and `LocalDraftProvider` retries once on timeout.
