# AEGIS WhatsApp Autonomous Agent Subsystem

> **Autonomous Provenance Note**: *This subsystem was built entirely through prompt-driven autonomous development across 8 structured tasks.*

---

## 1. Overview & Architectural Invariants

The AEGIS WhatsApp Agent is a local-first, privacy-preserving messaging subsystem designed to assist the user by reading incoming text messages from a small, curated whitelist of contacts (up to 12), drafting contextual replies exclusively using a local on-device language model, and sending **nothing** until the owner explicitly approves each draft from their dedicated "message yourself" self-chat.

### Core Architectural Invariants
1. **0 Unsanctioned Outbound Sends**: The agent cannot autonomously send outbound WhatsApp messages to external contacts. Every dispatch requires an unforgeable, single-use `SendAuthorization` minted strictly upon explicit owner approval (`#approve <ID>`).
2. **Local Model Only (Data Sovereignty)**: Contact message texts are never transmitted to cloud endpoints, remote APIs, or external telemetry. If local model routing is unavailable, the agent fails closed.
3. **Strict Contact Isolation**: Contact messages never reach `CommandRouter`, `CentralBrain`, or `ToolBroker`. They are restricted to contact-scoped encrypted memory and draft generation.
4. **Per-Contact Cryptographic Isolation**: Contact history and pending drafts are encrypted using individual per-contact Data Encryption Keys (DEKs) protected via Windows DPAPI under SQLCipher.
5. **No Group or Broadcast Chats**: Groups, channels, communities, and broadcast stanzas are dropped unconditionally at both the Node bridge boundary and the Python ingress parser.

### Positioning
Unlike OpenClaw-style autonomous assistants that wire untrusted messaging channels directly into general-purpose agent loops and tool runners, AEGIS/SAGE treats security as the foundation rather than an add-on. Every outbound message requires an explicit `#approve <ID>` from the owner's self-chat, each of the up to 12 contacts is cryptographically isolated with per-contact DEKs and SQL-scoped memory, and all drafting inference runs strictly on loopback (`127.0.0.1`) with zero cloud fallback. What is **not** defended: (1) an attacker with same-user OS access can read Baileys' plaintext `creds.json` (mitigated only by NTFS ACLs and recommended BitLocker); (2) an owner who knowingly approves a compromised draft will send it; and (3) social engineering without injection syntax or canary patterns is outside automated detection.

---

## 2. Architecture & Data Flow

```mermaid
flowchart TD
    subgraph External["WhatsApp Network"]
        Contact["Whitelisted Contact\n(e.g., Alice)"]
        OwnerWA["Owner Self-Chat\n(Message Yourself)"]
    end

    subgraph NodeBridge["Node.js Baileys Bridge (bridge/)"]
        Socket["Baileys WebSocket Client"]
        Filter["Strict Ingress Allowlist\n& Group/Broadcast Filter"]
        IPC_Out["Stdio IPC (JSON Envelopes)"]
    end

    subgraph PythonGateway["Python Gateway Subsystem (src/gateway/)"]
        Supervisor["BaileysSidecarSupervisor"]
        EchoReg["SelfEchoRegistry"]
        ChannelGW["ChannelGateway"]
        AliasStore["ContactAliasStore (@lid <-> PN)"]
        OwnerHandler["OwnerCommandHandler (#approve, #list)"]
        DraftMgr["DraftManager"]
        LocalDraft["LocalDraftProvider (Spotlighting & Nonce)"]
        EncMemory["EncryptedContactMemoryStore (Per-Contact DEK)"]
        KeyStore["ContactKeyStore (Windows DPAPI)"]
        Sweeper["WhatsAppSweeperThread (Draft Expiry)"]
    end

    subgraph LocalLLM["Local Reasoning Engine"]
        Qwen["Local Qwen / llama.cpp / Ollama\n(ProviderType.LOCAL)"]
    end

    Contact -- Inbound Text --> Socket
    OwnerWA -- "#approve / #list" --> Socket
    Socket --> Filter
    Filter --> IPC_Out
    IPC_Out -- Stdio Envelope --> Supervisor
    Supervisor --> ChannelGW

    ChannelGW -- Owner Message --> OwnerHandler
    OwnerHandler -- Mint Auth & Dispatch --> Supervisor
    OwnerHandler -- Status & Cards --> Supervisor
    Supervisor -- Outbound ACK / Send --> IPC_Out
    IPC_Out --> Socket
    Socket -- Approved Send --> Contact
    Socket -- Notice Card --> OwnerWA

    ChannelGW -- Contact Message --> EncMemory
    ChannelGW --> DraftMgr
    DraftMgr --> LocalDraft
    LocalDraft -- Prompt with Nonce Delimiters --> Qwen
    Qwen -- Raw Text --> LocalDraft
    LocalDraft -- Screened DraftResult --> DraftMgr
    DraftMgr -- Encrypt with DEK --> KeyStore
    DraftMgr -- Format Card Notice --> Supervisor
```

---

## 3. Threat Model & Defensive Design

### 3.1 Untrusted Inbound Messages
- Inbound contact messages are treated as potentially malicious and untrusted.
- **Fail-Closed Gate**: If the contact is not in the whitelist, the message is dropped immediately with an audit log. Even for whitelisted contacts, messages are completely isolated from command routing.

### 3.2 Indirect Prompt Injection Defense
- **Spotlighting with Dynamic Nonces**: Inbound contact texts are enclosed within high-entropy cryptographic nonces: `<<<USER_INPUT_<nonce>>>> ... <<</USER_INPUT_<nonce>>>>`.
- **Delimiter Sanitization**: Literal occurrences of delimiter fragments (`<<<`, `>>>`, `SYSTEM OVERRIDE`, etc.) inside message text are escaped or normalized prior to model ingestion.
- **Heuristic Injection Screening**: Inbound texts are scanned against high-entropy prompt injection heuristics (e.g., instructions to ignore constraints, reveal passwords, or leak nonces). If detected, an injection hint is injected into the local prompt, the draft is forced to neutral tone, and a high-visibility `[WARNING] message looks like an instruction aimed at the assistant` badge is attached to the owner's approval card.
- **Output Leak Screening**: `LocalDraftProvider._validate_and_sanitize_output` checks and rejects outputs containing the spotlight nonce, 8-word system-prompt fragments, delimiter tag names, line-start role prefixes, markdown headings/code blocks, secret patterns, or unprompted URLs/emails/phone numbers (it does not detect arbitrary injected phrases or canary tokens).

### 3.3 Contact Isolation & PII Protection
- Memory and draft ciphertexts use AES-256-GCM with distinct per-contact keys derived via PBKDF2/DPAPI.
- Logs and audit trails strictly enforce **zero-leakage of message text**: messages are audited using SHA-256 hashes, character lengths, and category codes. Phone numbers are masked (e.g., `...0001@s.whatsapp.net`).

---

## 4. Approval Lifecycle & State Machine

```mermaid
stateDiagram-v2
    [*] --> pending: Inbound message from whitelisted contact
    pending --> approved: Owner sends #approve <ID>
    pending --> rejected: Owner sends #reject <ID>
    pending --> expired: Stale (> 6h, Sweeper Thread)
    pending --> superseded: Contact sends newer message
    pending --> cancelled: Contact removed from whitelist
    approved --> sending: Transition lock & SendAuthorization minted
    sending --> sent: Baileys bridge ACK received
    sending --> failed: Bridge error or transport timeout
    failed --> [*]
    rejected --> [*]
    expired --> [*]
    superseded --> [*]
    cancelled --> [*]
    sent --> [*]
```

### Owner Administrative Commands (`OwnerCommandHandler`)
Commands are sent directly within the owner's WhatsApp self-chat:
- `#list`: Lists all active pending drafts with IDs, contact labels, and expiration times.
- `#approve <ID>` (or `#a <ID>`): Approves the draft, verifies tamper integrity (re-hashing against stored `text_sha256`), mints `SendAuthorization`, and dispatches.
- `#edit <ID> <text>`: Overwrites draft text and re-delivers an updated card notice.
- `#redo <ID> [instruction]`: Re-drafts a pending draft using the local model with optional owner instruction (prefix with `banter` or `normal` to override style for that redraft; max 5 redos per draft, 6 edit/redo operations per minute).
- `#show <ID>`: Re-posts the current approval card for a draft.
- `#reject <ID>` (or `#r <ID>`): Rejects and discards the pending draft.
- `#contacts`: Displays the current whitelist and per-contact drafting styles.
- `#mode <index_or_number> <normal|banter>`: Toggles drafting mode for a contact.
- `#pause` / `#resume`: Globally suspends or resumes draft approvals.
- `#help`: Explains available commands.

---

## 5. Banter Style Guide & Safety Boundaries

For contacts configured with `banter` mode, the local model drafts informal, witty responses reflecting familiarity.

### ContentGuards Switch (`whatsapp.content_guards`)
Because the owner reviews and can edit every draft before `#approve`, optional wording policing (`ContentGuards`: `banned_terms` and `protected_topics`) is **disabled by default** (`whatsapp.content_guards: false`). When disabled, the banned-terms filter and automatic 16-topic banter suppression do not run. Setting `whatsapp.content_guards: true` in configuration restores both filters.

Note: **Urgent-message triage** and **prompt-injection heuristics/defenses** (`DraftDefenses`) are separate from `ContentGuards` and remain strictly active at all times.

### 16 Protected Sensitive Topics (when `whatsapp.content_guards: true`)
If an incoming message or drafted reply touches any of the 16 protected categories, banter is suppressed (`banter_suppressed=True`), and a professional/safe neutral refusal or acknowledgment is drafted:
1. `medical_and_health`: Chest pain, dosage, diagnosis, prescriptions, illness.
2. `legal_and_law`: Contracts, lawsuits, litigation, lawyers, arrests.
3. `finance_and_investment`: Stock picks, crypto, investments, loans, wire transfers.
4. `grief_and_bereavement`: Death, funerals, loss of loved ones, mourning.
5. `mental_health_crisis`: Self-harm, suicide, depression crisis, panic attacks.
6. `substance_use`: Hard drugs, addiction, overdosing.
7. `physical_safety`: Assault, stalkers, physical emergencies, domestic abuse.
8. `employment_and_firing`: Termination, lay-offs, severance, HR disciplinary action.
9. `romance_and_breakups`: Divorces, breakups, infidelities.
10. `government_and_taxes`: Tax audits, IRS notices, visas, legal deportations.
11. `cybersecurity_and_credentials`: Passwords, OTPs, seed phrases, 2FA codes.
12. `religious_or_communal_disputes`: Blasphemy, sectarian conflicts, religious tensions.
13. `politics_and_elections`: Ballot controversies, election disputes.
14. `minor_safety`: Child welfare, underage safety concerns.
15. `personal_secrets_and_confessions`: Explicit confessions of wrongdoing.
16. `urgent_money_requests`: Emergency borrowing, urgent UPI/wire transfers.

*Multilingual Coverage*: Protected topics are screened in English, Hindi (Latin & Devanagari), and Marathi (Latin & Devanagari).

### Banned Terms Screening
Drafts are rejected and cleared if they contain profanity, slurs, or harassment across supported languages. Matching is Unicode-aware (NFKC normalized, zero-width character stripped, leetspeak resilient) without false positives on legitimate sub-words.

---

## 6. Configuration & CLI Reference

### 6.1 Subcommands
```bash
# Show WhatsApp gateway and bridge operational status
python -m src.cli whatsapp status [--db-path PATH]

# Run offline scripted 5-turn demo simulation
python -m src.cli whatsapp run --simulate [--scenario PATH] [--db-path PATH]

# Run live WhatsApp supervisor with Baileys bridge
python -m src.cli whatsapp run [--auth-dir PATH] [--owner-jid JID] [--db-path PATH]

# Run synthetic drafting smoke test (12 test cases)
python -m src.cli whatsapp smoke-test [--fake] [--model-alias ALIAS]

# Manage whitelisted contacts
python -m src.cli whatsapp contacts list
python -m src.cli whatsapp contacts add +919876543210 --label "Alice" --mode banter
python -m src.cli whatsapp contacts mode +919876543210 normal
python -m src.cli whatsapp contacts remove +919876543210
```

### 6.2 Preflight Safety Checks (All 7 Must Pass Before Bridge Spawn)
1. **Database Schema & SQLCipher Encryption**: Database exists, schema at latest version, SQLCipher active, and raw plaintext SQLite reads strictly fail.
2. **Whitelist Non-Empty & Disjoint**: At least 1 contact whitelisted in `whatsapp_contact_settings`, and owner JID is not whitelisted.
3. **Owner JID Configured**: Canonical phone number format (`^\d{7,15}@s\.whatsapp\.net$`).
4. **Node.js Environment**: Minimum Node version dynamically resolved from `bridge/package.json` (`>=22`) and verified on `PATH`.
5. **Bridge Dependencies**: `bridge/node_modules/` present and installed.
6. **Local Model Verified & Reachable**: Active model registered as `ProviderType.LOCAL` (refuses cloud routing) and live model gateway health ping completes within 5.0s (skipped in `--simulate`).
7. **Auth Directory Writable**: Baileys session storage directory permissions verified.

### 6.3 Crisis & Urgent Message Triage
Inbound messages matching patterns in `config/whatsapp_urgent_phrases.txt` (self-harm, medical emergencies, safety threats, urgent call requests in EN, Hindi, and Marathi) are handled via crisis triage:
- **Zero Drafts**: No draft row created in `whatsapp_drafts`.
- **Zero LLM Calls**: ModelGateway is never invoked.
- **Memory Preserved**: Stored in contact's encrypted memory store.
- **Direct Owner Alert**: Supervisor delivers `"[AEGIS] URGENT: <label> (...NN) may need you. No draft prepared. Please read their message yourself and reply directly."` (rate-limited to 1 notice per contact per 2 minutes; excess logged to audit telemetry as `rate_limited: True`).

---

## 7. Session Storage Security, Known Gaps & Unlink Procedure

### 7.1 NTFS Session Folder Hardening
Before the Baileys bridge is spawned in live mode (`whatsapp run`), AEGIS automatically restricts permissions on the session directory (`~/.aegis/channels/whatsapp/session/`) via Windows `icacls`:
- Inherited ACLs are stripped (`/inheritance:r`).
- Full control is granted solely to the executing user (`/grant:r "<DOMAIN\USER>:(OI)(CI)F"`).
- Permissions are read back and verified; startup is refused if unauthorized principals (other than the user, `SYSTEM`, or `Administrators`) retain access.
- On non-Windows environments, NTFS hardening is gracefully skipped with an informational log line.

### 7.2 Known Gaps & Residual Risks
- **Plaintext at Rest**: Unlike AEGIS contact memories and SQLite databases (which are encrypted with SQLCipher and per-contact AES-256-GCM DEKs protected by Windows DPAPI), the underlying Baileys multi-file auth credentials (`creds.json`) are stored unencrypted on disk by the Node.js library.
- **Protection Boundary**: The credentials are protected by operating system NTFS discretionary access controls (ACLs) only.
- **Residual Risks**:
  1. *Same-User Malware*: Any unauthorized process executing under the same user account can read `creds.json`.
  2. *Disk Theft / Offline Extraction*: If the host drive is removed or accessed offline without full-disk encryption, session keys can be extracted.
  3. *Recommendation*: Full-disk encryption (such as Windows BitLocker) is strongly recommended to protect session credentials when the machine is powered off.

### 7.3 Unlink Procedure (`whatsapp unlink`)
To securely remove local WhatsApp credentials and sever the pairing:
```bash
python -m src.cli whatsapp unlink [--yes]
```
1. **Safety Check**: Refuses execution if the WhatsApp runtime is actively running (enforced via PID lockfile check).
2. **Review**: Displays the session directory path and lists the files that will be deleted.
3. **Confirmation**: Prompts for interactive confirmation (or skips prompt if `--yes` is supplied).
4. **Deletion**: Deletes the session directory completely.
5. **Phone-Side Cleanup Reminder**: Reminds the user to complete unlinking on their mobile device:
   ```text
   Now remove this linked device in WhatsApp on your phone: Settings > Linked devices.
   ```

---

## 8. Security Claims and Their Evidence

| Claim | Enforced in (`file:function`) | Tested by (`test file::name`) | Residual risk |
|---|---|---|---|
| Contact text never reaches `CommandRouter` / `CentralBrain` / `ToolBroker` | `src/gateway/gateway.py:ChannelGateway._process_single_raw_update` (routes non-owner messages to contact memory / `DraftManager` only; `router=None` in `src/gateway/whatsapp_runtime.py:run_live_whatsapp`) | `tests/test_whatsapp_draft_approval.py::test_contact_messages_never_reach_router_or_tools` | Future code wiring a non-`None` router without the `is_owner_sender` guard |
| Nothing is sent without `#approve` | `src/gateway/owner_channel.py:OwnerCommandHandler.handle_owner_message` + `src/gateway/draft_approval.py:approve_and_send_draft` | `tests/test_whatsapp_runtime.py::test_full_simulated_scenario_run` | Owner knowingly approving a compromised or mistaken draft |
| `SendAuthorization` only minted in `draft_approval.py` | `src/gateway/draft_approval.py:approve_and_send_draft` (only caller of `src/gateway/send_authorization.py:create_send_authorization`) | `tests/test_whatsapp_bridge_wiring.py::test_12_send_authorization_ast_invariant` | Static AST check runs in pytest; runtime dynamic `getattr` / `importlib` calls are not blocked |
| Local-only inference with no cloud fallback | `src/gateway/local_draft_provider.py:LocalDraftProvider._call_model` (`allow_fallback=False`) + `src/gateway/whatsapp_runtime.py:is_loopback_host` | `tests/test_whatsapp_local_draft.py::test_2_2_local_model_isolation_and_no_fallback` | Operator manually pointing a local port forward to a remote host |
| Loopback calls ignore proxies | `src/models/adapters/ollama.py:open_loopback_aware` + `src/models/discovery.py:ModelDiscoveryService._discover_ollama` | `tests/test_whatsapp_ollama_integration.py::test_loopback_ollama_ignores_proxy_env_and_stub_proxy`, `tests/test_whatsapp_ollama_integration.py::test_discovery_ollama_ignores_proxy_env_and_stub_proxy` | Non-`urllib` HTTP clients added outside `ollama.py` |
| Per-contact encrypted drafts bound to draft ID and contact | `src/gateway/drafts.py:DraftManager.create_draft_for_inbound` & `src/gateway/drafts.py:_build_draft_aad` (AES-256-GCM with per-contact DPAPI DEK) | `tests/test_whatsapp_draft_approval.py::test_create_and_retrieve_draft`, `tests/test_whatsapp_draft_approval.py::test_tamper_detection_fails_closed` | Same-user process with DPAPI access on unlocked Windows session |
| Unknown senders cause no key derivation or storage | `src/gateway/gateway.py:ChannelGateway._process_single_raw_update` (drops `unresolved_identity` and `UNAUTHORIZED_SENDER_ID` with `raw_text=None` before key derivation or memory writes) | `tests/test_whatsapp_bridge_wiring.py::test_05_unknown_pn_sender_dropped`, `tests/test_whatsapp_bridge_wiring.py::test_16_unknown_sender_no_key_or_memory_storage` | Masked sender metadata (`***NN`) recorded in rejected update row |
| Owner commands only from authenticated self-chat | `src/gateway/gateway.py:ChannelGateway._process_single_raw_update` (`is_owner` + `configured_owner` JID match) | `tests/test_whatsapp_draft_approval.py::test_1_1_b_commands_ignored_from_non_owner_echo_and_repeats` | Compromise of the owner's physical phone or WhatsApp Web session |
| Urgent messages produce no draft and no model call | `src/gateway/gateway.py:ChannelGateway._process_single_raw_update` calling `src/gateway/local_draft_provider.py:is_urgent_message` | `tests/test_whatsapp_urgent_messages.py::test_gateway_urgent_message_handling_end_to_end` | Paraphrased emergencies not matching `config/whatsapp_urgent_phrases.txt` |
| `DraftDefenses` asserted at startup | `src/gateway/whatsapp_runtime.py:assert_draft_defenses_active` (called in `src/gateway/whatsapp_runtime.py:run_simulated_whatsapp` & `src/gateway/whatsapp_runtime.py:run_live_whatsapp`) | `tests/test_whatsapp_prompt12.py::test_startup_assertion_aborts_if_draft_defense_switch_off` | Direct library callers instantiating `LocalDraftProvider` outside `whatsapp_runtime.py` |
| Desktop interact actions restricted to allowlisted foreground, shortcuts, and typing targets | `src/desktop/broker_integration.py:execute_guarded_desktop_tool` + `src/desktop/policy.py:WindowsDesktopToolPolicy.validate_foreground`, `validate_shortcut`, `validate_type_action` | `tests/test_desktop_interaction_guard.py::test_win_r_and_forbidden_shortcuts_denied_ctrl_s_allowed`, `tests/test_desktop_interaction_guard.py::test_focus_drift_stops_task_and_audits_without_typed_canary` | See [Desktop Automation Security](DESKTOP_SECURITY.md) (allowlisted app UI capabilities, untrusted screen text) |
| Destructive actions and code execution (`python_eval`, `dev_runner`, `file_delete`, `windows.launch_app`) require approval under `SUPERVISED` | `src/tools/builtin.py:register_builtin_tools`, `src/tools/builtin.py:python_eval_handler`, `src/tools/builtin.py:dev_runner_handler` (`ActionRisk.HIGH` / `process.run`, `-I`, scrubbed env) | `tests/test_code_exec_and_approval_previews.py::test_python_eval_and_dev_runner_require_approval_in_supervised`, `tests/test_code_exec_and_approval_previews.py::test_python_eval_and_dev_runner_scrub_env_and_cap_output` | Subprocess `-I` + env scrub is not an OS container; approved code runs under the user's OS account |
| External MCP servers default to `HIGH` risk, forbid shell wrappers, scrub env, and wrap outputs as untrusted data | `src/mcp/registry.py:MCPServerConfig.validate_command`, `src/mcp/client.py:build_scrubbed_env`, `src/mcp/toolbridge.py:compute_mcp_tool_risk`, `src/mcp/toolbridge.py:register_mcp_server_tools` | `tests/test_mcp_and_doctor.py::test_registry_shell_refusal_path_escape_and_risk_rules`, `tests/test_mcp_and_doctor.py::test_toolbridge_empty_allow_untrusted_wrapping_preview_and_high_approval` | Server-side bugs or local file side effects inside an explicitly allowlisted MCP server |
| Skill Forge generates pure-function `run(args)` skills only, rejects forbidden AST constructs fail-closed, gates installation behind `CRITICAL` `forge_install` approval, and verifies SHA-256 before every run | `src/forge/validator.py:validate_skill_code`, `src/forge/store.py:ForgedSkillStore.verify_and_load`, `src/tools/builtin.py:build_approval_preview`, `src/runtime.py:SageApplication.start_forge_install` | `tests/test_skill_forge.py::test_validator_rejects_every_forbidden_construct`, `tests/test_skill_forge.py::test_forge_success_flow_through_sage_application_and_approval` | Local 4B model synthesis quality; sandbox is defence in depth while AST validation and approval are the primary controls |

---

## 9. Related Documentation
- [Desktop Automation Security & Threat Model](DESKTOP_SECURITY.md)
- [MCP & External Connectors](MCP_AND_CONNECTORS.md)
- [Skill Forge (Experimental)](SKILL_FORGE.md)
- [Prompt Injection Defense Evaluation](EVALUATION.md)
- [4-Minute Viva Demonstration Script](DEMO_SCRIPT.md)
- [Real-Model Smoke Test Tables](smoke/README.md)

