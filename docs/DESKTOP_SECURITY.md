# Desktop Automation Security & Threat Model

## 1. Threat Model & Implemented Controls

| Threat | Control | Enforced in (`file:function`) | Tested by (`test file::name`) |
|---|---|---|---|
| Arbitrary shell/registry/process tools exposed by MCP server | Explicit `--tools` whitelist (`Snapshot, Screenshot, DisplayInventory, Wait, WaitFor, Click, Type, Scroll, Move, Shortcut, App, ControlStatus`) + `ANONYMIZED_TELEMETRY=false` + manifest filter | `src/desktop/mcp_client.py:WindowsMCPClient._spawn_process`, `src/desktop/policy.py:WindowsDesktopToolPolicy.validate_tool_manifest` | `tests/test_windows_desktop_automation.py::test_mcp_client_handshake_and_filtering` |
| Launching unapproved binaries (e.g. `cmd.exe`, `powershell.exe`) | Exact `.exe` basename allowlist + shell-metacharacter and `..` rejection | `src/desktop/policy.py:WindowsDesktopToolPolicy.validate_application_launch` | `tests/test_windows_desktop_automation.py::test_application_allowlist_enforcement` |
| Clicking/typing into an unapproved or unknown window | Pre-action foreground window check via `Snapshot` + Win32 HWND->process resolution (`DESKTOP_FOREGROUND_UNKNOWN`, `DESKTOP_FOREGROUND_DENIED`) | `src/desktop/broker_integration.py:execute_guarded_desktop_tool`, `src/desktop/policy.py:WindowsDesktopToolPolicy.validate_foreground` | `tests/test_desktop_interaction_guard.py::test_unknown_and_non_allowlisted_foreground_denied` |
| Escaping allowlist via `Win+R`, `Alt+Tab`, `Ctrl+Alt+Del`, `Ctrl+Shift+Esc` | Data-driven `WindowsMCPConfig.allowed_shortcuts` whitelist + hard-denied system keys (`DESKTOP_SHORTCUT_DENIED`) | `src/desktop/policy.py:WindowsDesktopToolPolicy.validate_shortcut` | `tests/test_desktop_interaction_guard.py::test_win_r_and_forbidden_shortcuts_denied_ctrl_s_allowed` |
| Typing commands into shells/admin tools/Run dialog or injecting control chars | Hard denylist (`cmd.exe`, `powershell.exe`, `pwsh.exe`, `wt.exe`, `conhost.exe`, `regedit.exe`, `mmc.exe`, `taskmgr.exe`, `msiexec.exe`, title `Run`), control-char filter (only `\n`, `\t`), 2000-char cap (`DESKTOP_TYPE_TARGET_DENIED`) | `src/desktop/policy.py:WindowsDesktopToolPolicy.validate_type_action` | `tests/test_desktop_interaction_guard.py::test_typing_into_shell_and_run_dialog_denied_even_if_allowlisted`, `tests/test_desktop_interaction_guard.py::test_allowlisted_foreground_and_control_chars_and_length` |
| Focus stealing mid-action | Post-action foreground re-check; halts immediately and audits `DESKTOP_FOCUS_DRIFT` without logging typed text | `src/desktop/broker_integration.py:execute_guarded_desktop_tool` | `tests/test_desktop_interaction_guard.py::test_focus_drift_stops_task_and_audits_without_typed_canary` |

## 2. Residual Risks

1. **Approval binding split:** `TrustAuthority` binds approval records to `action_name` (and consumes them single-use), while `Supervisor` binds `step_id + tool_name + canonical arguments` in its checkpoint; `ApprovalStore` rows themselves do not pin canonical arguments.
2. **Untrusted screen text:** Accessibility trees and screenshots (`untrusted_data=True`) can contain prompt-injection text from web pages or documents.
3. **Physical input visibility:** Simulated mouse/keyboard input is visible on screen and shares the active user's unlocked desktop session.
4. **In-app UI capabilities:** An allowlisted application (e.g. Notepad or a browser) can still perform any action its own UI exposes (such as saving over a file inside user-accessible folders).

## 3. Setup & Hands-Off Warning

- **Install backend (owner-managed, offline/cached):** `uv tool install windows-mcp` (verified `windows-mcp v0.9.1` at `%USERPROFILE%\.local\bin\windows-mcp.exe`).
- **Config keys:**
  - Uncommitted local desktop config (`%USERPROFILE%\.aegis\desktop_config.json`): `enabled`, `executable_path`, `watcher_executable_path`, `allowed_applications`, `allowed_tools`, `allowed_shortcuts`, `require_approval_for_actions`.
  - Demo approval tier: `autonomy_profile.tier` set to `SUPERVISED` (`AutonomyTier.SUPERVISED`, tier 2) so `LOW`/`MEDIUM` guarded interactions proceed and `HIGH`/`CRITICAL` (`windows.launch_app`, `file_delete`) still prompt.
- **Hands-off warning:** Live GUI scripts (`scripts/gui_reality_check.py`) print a 20-second warning (`"Desktop automation starts in 20 seconds. Do not touch the keyboard or mouse."`) before starting.
