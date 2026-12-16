"""SAGE Built-in Tools -- Safe Local Execution Primitives.

Canonical Reference:
    docs/specifications/AEGIS_TECHNICAL_FOUNDATION_SPECIFICATION.md § Tool Broker

Registers safe default tools for local file operations and code execution.
All tools require explicit capability tokens from TrustAuthority and are
sanitized upon completion.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

from src.storage.paths import (
    get_default_data_dir,
    get_default_sage_home,
    get_repo_root,
    is_path_inside_recovery_repo,
)
from src.tools.broker import ToolBroker
from src.tools.models import (
    ParamType,
    ToolDefinition,
    ToolParameterSchema,
)
from src.trust.capability import ActionRisk, ResourceScope


def _validate_safe_path(target_path: Path, scope: ResourceScope) -> Path:
    """Ensure path does not violate safety boundaries."""
    resolved = target_path.resolve()
    if is_path_inside_recovery_repo(resolved):
        raise PermissionError(f"Modifying recovery directory '{resolved}' is forbidden.")
    # Prevent tampering with git internal object database
    for part in resolved.parts:
        if part.lower() == ".git":
            raise PermissionError(f"Accessing git internal directory '{resolved}' is forbidden.")
    if scope.filesystem_prefixes:
        resolved_str = str(resolved).lower()
        allowed = False
        for prefix in scope.filesystem_prefixes:
            p_res = str(Path(prefix).resolve()).lower()
            if resolved_str == p_res or resolved_str.startswith(p_res + os.sep):
                allowed = True
                break
        if not allowed:
            p_list = sorted(scope.filesystem_prefixes)
            raise PermissionError(f"Path '{resolved}' is outside allowed scope prefixes: {p_list}")
    return resolved


_SYSTEM_FORBIDDEN_DIRS = (
    Path("C:/Windows"),
    Path("C:/Program Files"),
    Path("C:/Program Files (x86)"),
    Path("C:/ProgramData"),
    Path("C:/Users"),
)


# Core paths whose removal would destroy source, tests, policy/config or runtime state.
_PROTECTED_REPO_DIRS = (
    ".git",
    "bridge",
    "config",
    "migrations",
    "scripts",
    "src",
    "tests",
    "web",
)
_PROTECTED_ANY_DIR_NAMES = (".aegis",)
_PROTECTED_FILE_SUFFIXES = (".db", ".db-wal", ".db-shm", ".sqlite", ".sqlite3")


def _is_protected_core_path(resolved: Path) -> bool:
    """True if resolved is, is inside, or contains a protected core path.

    Compares the resolved path, so '..' segments, junctions, symlinked parents and
    Windows case differences all land on the same protected target.
    shortcut: only the listed core paths are matched; a renamed or profiled copy of
    the source tree is not recognised, upgrade by deriving the list from config.
    """
    name = resolved.name.lower()
    if name == ".env" or name.startswith(".env."):
        return True
    if resolved.suffix.lower() in _PROTECTED_FILE_SUFFIXES:
        return True
    if any(part.lower() in _PROTECTED_ANY_DIR_NAMES for part in resolved.parts):
        return True
    cores = [get_repo_root().resolve() / d for d in _PROTECTED_REPO_DIRS]
    cores.append(get_default_sage_home())
    for core in cores:
        # Both directions: refuse the core itself and any parent folder containing it.
        if resolved == core or resolved.is_relative_to(core) or core.is_relative_to(resolved):
            return True
    return False


def _validate_delete_path(raw_path: str, scope: ResourceScope) -> Path:
    """Strict path validation for reversible delete/restore.

    Blocks traversal, symlinks escaping the root, system/repo/home roots and core paths.
    """
    raw_p = Path(raw_path)
    if ".." in raw_p.parts:
        raise PermissionError(f"Path traversal ('..') is forbidden: '{raw_path}'")
    if raw_p.is_symlink():
        # Resolve target and still enforce all boundary checks; reject symlinks escaping scope
        target = raw_p.resolve(strict=False)
        _validate_safe_path(target, scope)
        raise PermissionError(f"Deleting symlinks directly is forbidden for safety: '{raw_path}'")

    resolved = _validate_safe_path(raw_p, scope)
    if resolved == Path(resolved.anchor):
        raise PermissionError(f"Deleting drive root '{resolved}' is forbidden.")
    if resolved == Path.home().resolve():
        raise PermissionError(f"Deleting user profile root '{resolved}' is forbidden.")
    if resolved == get_repo_root():
        raise PermissionError(f"Deleting repository root '{resolved}' is forbidden.")
    if _is_protected_core_path(resolved):
        raise PermissionError(
            f"'{resolved}' is a protected core path (source, tests, .git, config/policy, "
            "migrations, scripts, bridge, web, .env, database or .aegis data) or contains "
            "one; deleting it is forbidden."
        )
    for sys_dir in _SYSTEM_FORBIDDEN_DIRS:
        try:
            sys_res = sys_dir.resolve()
            inside_sys_dir = str(resolved).lower().startswith(str(sys_res).lower() + os.sep)
            if resolved == sys_res or (sys_res != Path("C:/Users").resolve() and inside_sys_dir):
                raise PermissionError(f"Deleting system directory '{resolved}' is forbidden.")
        except OSError:
            pass
    return resolved


def file_delete_handler(args: Dict[str, Any], scope: ResourceScope) -> str:
    """Reversibly move a file or folder to <data>/trash/<UTC timestamp>/<name>."""
    raw_path = str(args["path"])
    target = _validate_delete_path(raw_path, scope)
    if not target.exists():
        raise FileNotFoundError(f"Target not found: {raw_path}")

    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    trash_dir = get_default_data_dir() / "trash" / ts
    trash_dir.mkdir(parents=True, exist_ok=True)
    dest = trash_dir / target.name
    shutil.move(str(target), str(dest))

    meta = {
        "name": target.name,
        "original_path": str(target),
        "deleted_at_utc": ts,
    }
    (trash_dir / "metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return f"Moved '{target.name}' to reversible trash: {dest}"


def file_restore_handler(args: Dict[str, Any], scope: ResourceScope) -> str:
    """Restore the newest matching trash entry by name back to its original path."""
    name = str(args["name"]).strip()
    if not name or "/" in name or "\\" in name or ".." in name:
        raise PermissionError(f"Invalid trash entry name: '{name}'")

    trash_root = get_default_data_dir() / "trash"
    if not trash_root.is_dir():
        raise FileNotFoundError(f"No trash entries found for '{name}'.")

    for entry_dir in sorted(trash_root.iterdir(), key=lambda p: p.name, reverse=True):
        meta_file = entry_dir / "metadata.json"
        item_path = entry_dir / name
        if meta_file.is_file() and item_path.exists():
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            orig_path = _validate_delete_path(str(meta["original_path"]), scope)
            orig_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(item_path), str(orig_path))
            shutil.rmtree(entry_dir, ignore_errors=True)
            return f"Restored '{name}' to {orig_path}"

    raise FileNotFoundError(f"No trash entry found with name '{name}'.")


def file_write_handler(args: Dict[str, Any], scope: ResourceScope) -> str:
    """Write text content to a local file."""
    path_str = str(args["path"])
    content = str(args["content"])
    path = _validate_safe_path(Path(path_str), scope)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    byte_count = os.path.getsize(path)
    return f"File written successfully: {path.name} ({byte_count} bytes)"


def file_read_handler(args: Dict[str, Any], scope: ResourceScope) -> str:
    """Read text content from a local file."""
    path_str = str(args["path"])
    path = _validate_safe_path(Path(path_str), scope)
    if not path.is_file():
        raise FileNotFoundError(f"File not found: {path_str}")
    content = path.read_text(encoding="utf-8")
    return content


def file_list_handler(args: Dict[str, Any], scope: ResourceScope) -> str:
    """List files in a directory."""
    path_str = str(args.get("directory", "."))
    path = _validate_safe_path(Path(path_str), scope)
    if not path.is_dir():
        raise NotADirectoryError(f"Not a directory: {path_str}")
    items = sorted(os.listdir(path))
    return "\n".join(items) if items else "[EMPTY_DIRECTORY]"


_MAX_SUBPROCESS_OUTPUT_BYTES = 20 * 1024
_BIDI_CONTROL_CHARS = frozenset(
    "\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
)


def _scrub_subprocess_env() -> Dict[str, str]:
    """Return a minimal environment without tokens, API keys, or proxy settings."""
    env: Dict[str, str] = {}
    for key in ("SystemRoot", "PATH", "TEMP", "TMP"):
        val = os.environ.get(key)
        if val is not None:
            env[key] = val
    return env


def _resolve_subprocess_cwd(scope: ResourceScope) -> str:
    """Resolve a workspace working directory from scope, falling back to temp."""
    import tempfile

    for prefix in sorted(scope.filesystem_prefixes):
        p = Path(prefix)
        if p.is_dir():
            return str(p)
    return tempfile.gettempdir()


def _cap_output(text: str, limit: int = _MAX_SUBPROCESS_OUTPUT_BYTES) -> str:
    encoded = text.encode("utf-8", errors="replace")
    if len(encoded) <= limit:
        return text
    truncated = encoded[:limit].decode("utf-8", errors="ignore")
    return f"{truncated}\n[TRUNCATED_AT_20KB]"


def _sanitize_preview_text(raw: str, max_len: int) -> str:
    from src.models.errors import redact_secrets_from_text

    cleaned = "".join(
        " " if ch in ("\n", "\r", "\t") else ch
        for ch in raw
        if (ord(ch) >= 32 and ord(ch) != 127 and ch not in _BIDI_CONTROL_CHARS) or ch in (
            "\n",
            "\r",
            "\t",
        )
    )
    redacted = redact_secrets_from_text(cleaned)
    return redacted[:max_len]


def build_approval_preview(tool_name: Optional[str], args: Dict[str, Any]) -> str:
    """Build a sanitised, truncated human-readable preview for an approval request."""
    import json

    tname = tool_name or "unknown"
    if tname == "python_eval":
        code = str(args.get("code", ""))
        return f"python_eval code: {_sanitize_preview_text(code, 800)}"
    if tname == "dev_runner":
        vtype = str(args.get("verification_type", "syntax"))
        target = str(args.get("target", "."))
        vtype_text = _sanitize_preview_text(vtype, 40)
        target_text = _sanitize_preview_text(target, 200)
        return f"dev_runner type={vtype_text} target={target_text}"
    if tname == "file_write":
        path_str = str(args.get("path", ""))
        content = str(args.get("content", ""))
        overwrite = Path(path_str).exists() if path_str else False
        return (
            f"file_write path={_sanitize_preview_text(path_str, 200)} "
            f"overwrite={overwrite} content={_sanitize_preview_text(content, 200)}"
        )
    if tname in ("file_delete", "file_restore"):
        target = str(args.get("path") or args.get("trash_id") or "")
        return f"{tname} target={_sanitize_preview_text(target, 200)}"
    if tname == "windows.launch_app":
        app = str(args.get("app_name") or args.get("application") or "")
        return f"windows.launch_app app={_sanitize_preview_text(app, 120)}"
    if tname == "windows.save_document_as":
        from src.desktop.deterministic_tools import describe_save_preview

        return describe_save_preview(args)
    if tname == "windows.open_local_file":
        from src.desktop.deterministic_tools import describe_open_preview

        return describe_open_preview(args)
    if tname == "windows.new_document":
        from src.desktop.deterministic_tools import describe_new_document_preview

        return describe_new_document_preview(args)
    if tname == "forge_install":
        sname = _sanitize_preview_text(str(args.get("name", "")), 50)
        desc = _sanitize_preview_text(str(args.get("description", "")), 160)
        val = _sanitize_preview_text(str(args.get("validation_summary", "pure=True")), 80)
        tests = _sanitize_preview_text(str(args.get("test_summary", "")), 80)
        code_preview = str(args.get("code", ""))[:800].replace("\r\n", "\n")
        return (
            f"forge_install name={sname} desc={desc} | validation={val} | tests={tests}\n"
            f"--- code (first 800 chars) ---\n{code_preview}"
        )
    if tname in ("email_send", "make_pdf", "web_research"):
        from src.tools.assistant import describe_assistant_preview

        return describe_assistant_preview(tname, args)
    if tname in (
        "make_docx",
        "make_xlsx",
        "make_markdown",
        "make_csv",
        "read_document",
        "web_fetch_text",
    ):
        from src.tools.general_tools import describe_general_preview

        return describe_general_preview(tname, args)
    if tname == "propose_change":
        from src.tools.proposal_tools import describe_propose_preview

        return describe_propose_preview(tname, args)
    if tname in ("search_workspace", "repo_map"):
        from src.tools.index_tools import describe_index_preview

        return describe_index_preview(tname, args)
    if tname.startswith("mcp."):
        parts = tname.split(".", 2)
        server = parts[1] if len(parts) > 1 else "unknown"
        mcp_tool = parts[2] if len(parts) > 2 else tname
        secret_tokens = (
            "token",
            "secret",
            "password",
            "passwd",
            "key",
            "auth",
            "cookie",
            "credential",
        )
        safe_args = {
            k: ("[REDACTED]" if any(tok in str(k).lower() for tok in secret_tokens) else v)
            for k, v in args.items()
        }
        return (
            f"{tname} server={_sanitize_preview_text(server, 64)} "
            f"tool={_sanitize_preview_text(mcp_tool, 80)} "
            f"args={_sanitize_preview_text(json.dumps(safe_args, default=str), 240)}"
        )
    return f"{tname} {_sanitize_preview_text(json.dumps(args, default=str), 300)}"


_SECRET_ARG_TOKENS = (
    "token",
    "secret",
    "password",
    "passwd",
    "apikey",
    "api_key",
    "auth",
    "cookie",
    "credential",
    "session",
)


def redact_arguments(args: Optional[Dict[str, Any]], max_value_len: int = 300) -> Dict[str, Any]:
    """Return the arguments with secret-looking values replaced and long text clipped."""
    from src.models.errors import redact_secrets_from_text

    safe: Dict[str, Any] = {}
    for key, value in (args or {}).items():
        name = str(key)
        if any(tok in name.lower() for tok in _SECRET_ARG_TOKENS):
            safe[name] = "[REDACTED]"
        elif isinstance(value, str):
            text = redact_secrets_from_text(value)
            safe[name] = text if len(text) <= max_value_len else text[:max_value_len] + "…"
        else:
            safe[name] = value
    return safe


def _approval_semantics(
    tool: str, args: Dict[str, Any]
) -> tuple[str, Optional[str], bool, str]:
    """Plain-English action, exact target, reversibility and how to undo it."""
    if tool == "windows.launch_app":
        app = str(args.get("app_name") or args.get("application") or args.get("name") or "").strip()
        return (
            f"Open the application “{app or 'unknown'}” on this computer",
            app or None,
            True,
            "Undo by closing the application.",
        )
    if tool == "windows.open_local_file":
        target = str(args.get("path") or args.get("file_path") or "").strip()
        if target.lower().startswith(("http://", "https://")):
            return (
                f"Open the web page “{target}” in the browser",
                target or None,
                True,
                "Nothing is typed or clicked on the page; undo by closing the tab.",
            )
        return (f"Open the file “{target}” in its default application", target or None, True,
                "Opening a file changes nothing on disk.")
    if tool == "windows.save_document_as":
        target = str(
            args.get("save_path") or args.get("path") or args.get("filename") or ""
        ).strip()
        return (f"Save the open document as “{target}”", target or None, True,
                "Undo by deleting the saved copy.")
    if tool == "windows.new_document":
        # The macro opens a blank, unsaved editor buffer and takes no filename:
        # never claim a name it cannot set.
        return ("Open a new blank document in the editor", None, True,
                "Undo by closing the document without saving.")
    if tool == "file_write":
        target = str(args.get("path", "")).strip()
        exists = bool(target) and Path(target).exists()
        action = (
            f"Overwrite the existing file “{target}”"
            if exists
            else f"Write a new file at “{target}”"
        )
        undo = (
            "Overwriting replaces the current content, and SAGE does not keep a copy."
            if exists
            else "Undo by deleting the new file."
        )
        return (action, target or None, not exists, undo)
    if tool == "file_delete":
        target = str(args.get("path", "")).strip()
        return (f"Move “{target}” to the SAGE trash", target or None, True,
                "Undo with file_restore while the item is still in the trash.")
    if tool == "file_restore":
        target = str(args.get("trash_id") or args.get("path") or "").strip()
        return (f"Restore “{target}” from the SAGE trash", target or None, True,
                "Undo by deleting it again.")
    if tool == "file_read":
        target = str(args.get("path", "")).strip()
        return (f"Read “{target}”", target or None, True, "Reading changes nothing.")
    if tool == "email_send":
        to = str(args.get("to") or args.get("recipient") or "").strip()
        subject = str(args.get("subject") or "").strip()
        detail = f"Send an email to “{to}”" + (f" with subject “{subject}”" if subject else "")
        return (detail, to or None, False, "An email that has been sent cannot be recalled.")
    if tool in ("web_research", "web_fetch_text"):
        url = str(args.get("url") or args.get("query") or "").strip()
        return (
            f"Fetch “{url}” from the web",
            url or None,
            True,
            "Fetching changes nothing on this computer.",
        )
    if tool == "python_eval":
        return ("Run a Python snippet on this computer", "local Python process", False,
                "Arbitrary code can change files or settings; SAGE cannot undo it.")
    if tool == "dev_runner":
        target = str(args.get("target") or ".").strip()
        return (f"Run the linter or test command on “{target}”", target, True,
                "Running checks changes no source files.")
    if tool == "forge_install":
        name = str(args.get("name") or "").strip()
        return (f"Install the generated tool “{name}” into SAGE", name or None, True,
                "Undo by removing the installed tool.")
    if tool == "propose_change":
        target = str(args.get("path") or args.get("target") or "").strip()
        return (f"Propose a code change to “{target}”", target or None, True,
                "A proposal is not applied until you accept it.")
    if tool.startswith("mcp."):
        parts = tool.split(".", 2)
        server = parts[1] if len(parts) > 1 else "unknown"
        return (f"Call the external tool “{tool}” through the MCP server “{server}”",
                server, False, "An external tool's effects cannot be undone by SAGE.")
    if tool in ("make_pdf", "make_docx", "make_xlsx", "make_markdown", "make_csv"):
        target = str(
            args.get("path") or args.get("output_path") or args.get("filename") or ""
        ).strip()
        return (f"Create the document “{target}”", target or None, True,
                "Undo by deleting the created document.")
    return (f"Run the tool “{tool}” with the arguments shown", None, False,
            "SAGE cannot undo this action automatically.")


def build_approval_details(
    tool_name: Optional[str],
    args: Optional[Dict[str, Any]],
    risk_level: Optional[str] = None,
    *,
    step_id: Optional[str] = None,
    binding_sha256: Optional[str] = None,
    fallback_action: Optional[str] = None,
    fallback_summary: Optional[str] = None,
) -> Dict[str, Any]:
    """Structured approval description built from the validated tool call.

    ``fallback_action``/``fallback_summary`` are used only when the originating
    step is no longer available; the result then says so instead of inventing
    arguments.
    """
    safe_args = redact_arguments(args)
    risk = str(risk_level or "UNKNOWN").upper()

    if tool_name:
        action, target, reversible, undo = _approval_semantics(tool_name, dict(args or {}))
        return {
            "tool": tool_name,
            "action": action,
            "target": target,
            "arguments": safe_args,
            "risk": risk,
            "reversible": reversible,
            "undo": undo,
            "step_id": step_id,
            "binding": binding_sha256[:16] if binding_sha256 else None,
            "available": True,
            "summary": fallback_summary or build_approval_preview(tool_name, dict(args or {})),
        }

    return {
        "tool": None,
        "action": fallback_action or "A restricted action is waiting",
        "target": None,
        "arguments": safe_args,
        "risk": risk,
        "reversible": False,
        "undo": (
            "The original step details are no longer stored, "
            "so SAGE cannot say what this will change."
        ),
        "step_id": step_id,
        "binding": binding_sha256[:16] if binding_sha256 else None,
        "available": False,
        "summary": fallback_summary,
    }


def python_eval_handler(args: Dict[str, Any], scope: ResourceScope) -> str:
    """Execute arbitrary Python code in an isolated subprocess (-I, scrubbed env).

    Requires approval.
    """
    code = str(args["code"])
    proc = subprocess.run(
        [sys.executable, "-I", "-c", code],
        capture_output=True,
        text=True,
        timeout=15.0,
        env=_scrub_subprocess_env(),
        cwd=_resolve_subprocess_cwd(scope),
    )
    output = proc.stdout
    if proc.stderr:
        output += f"\n[stderr]\n{proc.stderr}"
    if proc.returncode != 0:
        output += f"\n[exit_code: {proc.returncode}]"
    return _cap_output(output.strip() or "[NO_OUTPUT]")


def file_search_handler(args: Dict[str, Any], scope: ResourceScope) -> str:
    """Search for a text pattern in files within a directory."""
    path_str = str(args.get("directory", "."))
    pattern = str(args.get("pattern", ""))
    ext_filter = args.get("extension")
    path = _validate_safe_path(Path(path_str), scope)
    if not path.is_dir():
        raise NotADirectoryError(f"Not a directory: {path_str}")

    matches = []
    for root, _, files in os.walk(path):
        for f in sorted(files):
            if ext_filter and not f.endswith(str(ext_filter)):
                continue
            file_p = Path(root) / f
            try:
                text = file_p.read_text(encoding="utf-8", errors="ignore")
                for line_idx, line in enumerate(text.splitlines(), start=1):
                    if pattern.lower() in line.lower():
                        rel = os.path.relpath(file_p, path)
                        matches.append(f"{rel}:{line_idx}: {line.strip()[:100]}")
                        if len(matches) >= 50:
                            break
            except Exception:
                continue
        if len(matches) >= 50:
            break

    return "\n".join(matches) if matches else "[NO_MATCHES_FOUND]"


def dev_runner_handler(args: Dict[str, Any], scope: ResourceScope) -> str:
    """Execute controlled project development verification in a subprocess."""
    v_type = str(args.get("verification_type", "syntax"))
    target = str(args.get("target", "."))
    code_snippet = args.get("code")

    if v_type == "syntax":
        if code_snippet:
            code = f"compile({repr(str(code_snippet))}, '<snippet>', 'exec'); print('SYNTAX_VALID')"
        else:
            code = (
                "import py_compile, sys; "
                f"sys.exit(0 if py_compile.compile(r'{target}', doraise=False) else 1)"
            )
        cmd = [sys.executable, "-c", code]
    elif v_type == "test":
        cmd = [sys.executable, "-m", "unittest", "discover", "-s", target, "-p", "*test*.py"]
    elif v_type == "lint":
        code = (
            "import ast; "
            f"ast.parse(open({repr(target)}, encoding='utf-8').read()); "
            "print('AST_SYNTAX_OK')"
        )
        cmd = [sys.executable, "-c", code]
    else:
        raise ValueError(f"Unsupported verification_type: {v_type}")

    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=30.0,
        env=_scrub_subprocess_env(),
        cwd=_resolve_subprocess_cwd(scope),
    )
    res = proc.stdout.strip()
    if proc.stderr:
        res += f"\n[stderr]\n{proc.stderr.strip()}"
    if proc.returncode != 0:
        res += f"\n[exit_code: {proc.returncode}]"
    return _cap_output(res or "[VERIFICATION_SUCCESS]")


def research_query_handler(args: Dict[str, Any], scope: ResourceScope) -> str:
    """Query technical reference documentation via research providers."""
    import json

    from src.manager.research import (
        CompositeResearchProvider,
        ErrorClass,
        LocalDocResearchProvider,
        OnlineDocResearchProvider,
    )

    query = str(args["query"])
    err_cls_str = str(args.get("error_class", "UNKNOWN"))
    net_permitted = bool(args.get("network_permitted", False))

    err_cls = getattr(ErrorClass, err_cls_str, ErrorClass.UNKNOWN)
    if net_permitted and not scope.allowed_network_hosts:
        raise PermissionError("Online research requires explicit network capability.")
    local = LocalDocResearchProvider()
    online = OnlineDocResearchProvider(network_permitted=net_permitted) if net_permitted else None
    provider = CompositeResearchProvider(
        local_provider=local, online_provider=online, network_permitted=net_permitted
    )

    rec = provider.research(query=query, error_class=err_cls)
    if not rec:
        return "[NO_RESEARCH_FINDINGS]"

    return json.dumps(
        {
            "findings_summary": rec.findings_summary,
            "provider_type": rec.provider_type,
            "sources": [s.model_dump() for s in rec.sources],
            "suggested_adjustments": rec.suggested_adjustments,
        }
    )


FILE_WRITE_TOOL = ToolDefinition(
    name="file_write",
    description=(
        "Write UTF-8 text to a local file directly, with no application. Use "
        "only when no app is named; to type in Notepad, use windows.type then "
        "windows.save_document_as."
    ),
    action_name="filesystem.write",
    risk=ActionRisk.MEDIUM,
    scope=ResourceScope(filesystem_prefixes=frozenset(["."])),
    parameters=(
        ToolParameterSchema(
            name="path",
            param_type=ParamType.PATH,
            required=True,
            description="Relative or absolute file path to write to.",
        ),
        ToolParameterSchema(
            name="content",
            param_type=ParamType.STRING,
            required=True,
            description="Text content to write into the file.",
        ),
    ),
)

FILE_READ_TOOL = ToolDefinition(
    name="file_read",
    description="Read UTF-8 text content from a local file path.",
    action_name="filesystem.read",
    risk=ActionRisk.LOW,
    scope=ResourceScope(filesystem_prefixes=frozenset(["."])),
    parameters=(
        ToolParameterSchema(
            name="path",
            param_type=ParamType.PATH,
            required=True,
            description="Path of file to read.",
        ),
    ),
)

FILE_LIST_TOOL = ToolDefinition(
    name="file_list",
    description="List contents of a directory.",
    action_name="filesystem.list",
    risk=ActionRisk.LOW,
    scope=ResourceScope(filesystem_prefixes=frozenset(["."])),
    parameters=(
        ToolParameterSchema(
            name="directory",
            param_type=ParamType.PATH,
            required=False,
            description="Directory path to inspect (defaults to current working directory).",
        ),
    ),
)

PYTHON_EVAL_TOOL = ToolDefinition(
    name="python_eval",
    description=(
        "Execute arbitrary Python code in an isolated subprocess "
        "(-I, scrubbed env, 20 KB output cap, 15 s timeout). Requires user approval."
    ),
    action_name="process.run",
    risk=ActionRisk.CRITICAL,
    scope=ResourceScope(
        allowed_process_commands=frozenset([sys.executable, "python", "python.exe"])
    ),
    parameters=(
        ToolParameterSchema(
            name="code",
            param_type=ParamType.STRING,
            required=True,
            description="Python source code to execute.",
        ),
    ),
)

FILE_SEARCH_TOOL = ToolDefinition(
    name="file_search",
    description="Search text pattern across files in a directory.",
    action_name="filesystem.read",
    risk=ActionRisk.LOW,
    scope=ResourceScope(filesystem_prefixes=frozenset(["."])),
    parameters=(
        ToolParameterSchema(
            name="directory",
            param_type=ParamType.PATH,
            required=False,
            description="Directory path to search.",
        ),
        ToolParameterSchema(
            name="pattern",
            param_type=ParamType.STRING,
            required=True,
            description="Text pattern to search for.",
        ),
        ToolParameterSchema(
            name="extension",
            param_type=ParamType.STRING,
            required=False,
            description="Optional file extension filter (e.g. '.py').",
        ),
    ),
)

DEV_RUNNER_TOOL = ToolDefinition(
    name="dev_runner",
    description=(
        "Execute controlled project development verification (syntax, test, lint) "
        "in a scrubbed-env subprocess. Requires user approval."
    ),
    action_name="process.run",
    risk=ActionRisk.HIGH,
    scope=ResourceScope(
        allowed_process_commands=frozenset([sys.executable, "python", "python.exe"])
    ),
    parameters=(
        ToolParameterSchema(
            name="verification_type",
            param_type=ParamType.STRING,
            required=True,
            description="Verification type ('syntax', 'test', 'lint').",
        ),
        ToolParameterSchema(
            name="target",
            param_type=ParamType.STRING,
            required=False,
            description="Target file or directory path.",
        ),
        ToolParameterSchema(
            name="code",
            param_type=ParamType.STRING,
            required=False,
            description="Optional inline code string to evaluate.",
        ),
    ),
)

RESEARCH_QUERY_TOOL = ToolDefinition(
    name="research_query",
    description="Query local or permitted online developer documentation for error research.",
    action_name="filesystem.read",
    risk=ActionRisk.LOW,
    scope=ResourceScope(filesystem_prefixes=frozenset(["."])),
    parameters=(
        ToolParameterSchema(
            name="query",
            param_type=ParamType.STRING,
            required=True,
            description="Technical error search query.",
        ),
        ToolParameterSchema(
            name="error_class",
            param_type=ParamType.STRING,
            required=False,
            description="Categorized error class name.",
        ),
        ToolParameterSchema(
            name="network_permitted",
            param_type=ParamType.BOOLEAN,
            required=False,
            description="Whether network egress is permitted for online research.",
        ),
    ),
)


FILE_DELETE_TOOL = ToolDefinition(
    name="file_delete",
    description="Safely delete a file or folder by moving it to reversible trash.",
    action_name="filesystem.purge",
    risk=ActionRisk.CRITICAL,
    scope=ResourceScope(filesystem_prefixes=frozenset(["."])),
    parameters=(
        ToolParameterSchema(
            name="path",
            param_type=ParamType.PATH,
            required=True,
            description="Path of file or folder to move to trash.",
        ),
    ),
)

FILE_RESTORE_TOOL = ToolDefinition(
    name="file_restore",
    description="Restore the newest deleted file or folder from trash by name.",
    action_name="filesystem.write",
    risk=ActionRisk.MEDIUM,
    scope=ResourceScope(filesystem_prefixes=frozenset(["."])),
    parameters=(
        ToolParameterSchema(
            name="name",
            param_type=ParamType.STRING,
            required=True,
            description="Original filename or folder name to restore from trash.",
        ),
    ),
)


FORGE_INSTALL_TOOL = ToolDefinition(
    name="forge_install",
    action_name="forge.install",
    risk=ActionRisk.CRITICAL,
    scope=ResourceScope(),
    description="Install a validated pure-function forged skill after owner approval.",
    parameters=(
        ToolParameterSchema(
            name="name", param_type=ParamType.STRING, required=True, description="Skill name."
        ),
        ToolParameterSchema(
            name="description",
            param_type=ParamType.STRING,
            required=True,
            description="Skill description.",
        ),
        ToolParameterSchema(
            name="input_schema_json",
            param_type=ParamType.STRING,
            required=True,
            description="JSON input schema.",
        ),
        ToolParameterSchema(
            name="code",
            param_type=ParamType.STRING,
            required=True,
            description="Validated Python source.",
        ),
        ToolParameterSchema(
            name="test_cases_json",
            param_type=ParamType.STRING,
            required=True,
            description="JSON test cases.",
        ),
        ToolParameterSchema(
            name="validation_summary",
            param_type=ParamType.STRING,
            required=False,
            description="Validation summary.",
        ),
        ToolParameterSchema(
            name="test_summary",
            param_type=ParamType.STRING,
            required=False,
            description="Test summary.",
        ),
    ),
)


def register_builtin_tools(
    broker: ToolBroker,
    allowed_roots: Optional[Sequence[Path]] = None,
    forge_store: Optional[Any] = None,
) -> None:
    """Register the canonical suite of built-in safe local tools into the broker."""
    # Scope adjustment if specific roots provided
    write_tool = FILE_WRITE_TOOL
    read_tool = FILE_READ_TOOL
    list_tool = FILE_LIST_TOOL
    search_tool = FILE_SEARCH_TOOL
    research_tool = RESEARCH_QUERY_TOOL
    delete_tool = FILE_DELETE_TOOL
    restore_tool = FILE_RESTORE_TOOL

    if allowed_roots:
        root_strs = frozenset([str(r.resolve()) for r in allowed_roots])
        scope = ResourceScope(filesystem_prefixes=root_strs)
        write_tool = ToolDefinition(
            name=FILE_WRITE_TOOL.name,
            description=FILE_WRITE_TOOL.description,
            action_name=FILE_WRITE_TOOL.action_name,
            risk=FILE_WRITE_TOOL.risk,
            scope=scope,
            parameters=FILE_WRITE_TOOL.parameters,
        )
        read_tool = ToolDefinition(
            name=FILE_READ_TOOL.name,
            description=FILE_READ_TOOL.description,
            action_name=FILE_READ_TOOL.action_name,
            risk=FILE_READ_TOOL.risk,
            scope=scope,
            parameters=FILE_READ_TOOL.parameters,
        )
        list_tool = ToolDefinition(
            name=FILE_LIST_TOOL.name,
            description=FILE_LIST_TOOL.description,
            action_name=FILE_LIST_TOOL.action_name,
            risk=FILE_LIST_TOOL.risk,
            scope=scope,
            parameters=FILE_LIST_TOOL.parameters,
        )
        search_tool = ToolDefinition(
            name=FILE_SEARCH_TOOL.name,
            description=FILE_SEARCH_TOOL.description,
            action_name=FILE_SEARCH_TOOL.action_name,
            risk=FILE_SEARCH_TOOL.risk,
            scope=scope,
            parameters=FILE_SEARCH_TOOL.parameters,
        )
        research_tool = ToolDefinition(
            name=RESEARCH_QUERY_TOOL.name,
            description=RESEARCH_QUERY_TOOL.description,
            action_name=RESEARCH_QUERY_TOOL.action_name,
            risk=RESEARCH_QUERY_TOOL.risk,
            scope=scope,
            parameters=RESEARCH_QUERY_TOOL.parameters,
        )
        delete_tool = ToolDefinition(
            name=FILE_DELETE_TOOL.name,
            description=FILE_DELETE_TOOL.description,
            action_name=FILE_DELETE_TOOL.action_name,
            risk=FILE_DELETE_TOOL.risk,
            scope=scope,
            parameters=FILE_DELETE_TOOL.parameters,
        )
        restore_tool = ToolDefinition(
            name=FILE_RESTORE_TOOL.name,
            description=FILE_RESTORE_TOOL.description,
            action_name=FILE_RESTORE_TOOL.action_name,
            risk=FILE_RESTORE_TOOL.risk,
            scope=scope,
            parameters=FILE_RESTORE_TOOL.parameters,
        )

    broker.register(write_tool, inline_handler=file_write_handler)
    broker.register(read_tool, inline_handler=file_read_handler)
    broker.register(list_tool, inline_handler=file_list_handler)
    broker.register(PYTHON_EVAL_TOOL, inline_handler=python_eval_handler)
    broker.register(search_tool, inline_handler=file_search_handler)
    broker.register(DEV_RUNNER_TOOL, inline_handler=dev_runner_handler)
    broker.register(research_tool, inline_handler=research_query_handler)
    broker.register(delete_tool, inline_handler=file_delete_handler)
    broker.register(restore_tool, inline_handler=file_restore_handler)

    # Assistant suite: web_research, make_pdf, email_send (Prompt 27 Phase A).
    from src.tools.assistant import register_assistant_tools

    register_assistant_tools(broker, workspace_roots=allowed_roots)

    # General document/web tools (Prompt 28 Phase 2).
    from src.tools.general_tools import register_general_tools

    register_general_tools(broker, workspace_roots=allowed_roots)

    # Files in chat: unified generate_file -> artifacts output folder + card.
    from src.tools.generate import register_generate_tool

    register_generate_tool(broker)

    # Workspace search (Prompt 28 Phase 4.2): search_workspace + repo_map.
    from src.tools.index_tools import register_index_tools

    register_index_tools(broker, workspace_roots=allowed_roots)

    # Self-extension (Prompt 28 Phase 5.2): propose_change writes a review file only.
    from src.tools.proposal_tools import register_propose_change

    register_propose_change(broker)

    if forge_store is not None:
        def _forge_install_handler(args: Dict[str, Any], scope: ResourceScope) -> str:
            import json as _json

            from src.forge.spec import ForgeSpec, ForgeTestCase
            from src.forge.store import register_forged_skill
            from src.forge.validator import validate_skill_code

            code = str(args["code"])
            vres = validate_skill_code(code)
            if not vres.valid:
                raise ValueError(f"Forge validation failed: {[v.code for v in vres.violations]}")
            schema = _json.loads(str(args["input_schema_json"]))
            raw_tcs = _json.loads(str(args["test_cases_json"]))
            tcs = [ForgeTestCase(args=t["args"], expected=t["expected"]) for t in raw_tcs]
            spec = ForgeSpec(
                name=str(args["name"]),
                description=str(args["description"]),
                input_schema=schema,
                code=code,
                test_cases=tcs,
            )
            manifest = forge_store.install(spec, pure=vres.pure)
            tdef = register_forged_skill(broker, forge_store, spec.name)
            return _json.dumps(
                {
                    "installed": spec.name,
                    "tool": tdef.name,
                    "risk": tdef.risk.value,
                    "sha256": manifest["sha256"],
                }
            )

        broker.register(FORGE_INSTALL_TOOL, inline_handler=_forge_install_handler)
