"""SAGE Windows Desktop Automation Subsystem -- Configuration Model."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

logger = logging.getLogger(__name__)

DEFAULT_DESKTOP_CONFIG_PATH = Path.home() / ".aegis" / "desktop_config.json"

DEFAULT_ALLOWED_TOOLS: List[str] = [
    "Snapshot",
    "Screenshot",
    "DisplayInventory",
    "Wait",
    "WaitFor",
    "Click",
    "Type",
    "Scroll",
    "Move",
    "Shortcut",
    "App",
    "LaunchApp",
    "ControlStatus",
]

DEFAULT_DENIED_TOOLS: List[str] = [
    "PowerShell",
    "Registry",
    "FileSystem",
    "ProcessKill",
    "ScheduledTask",
    "Service",
    "Package",
    "Cmd",
    "Bash",
    "Net",
    "Terminal",
    "ExecuteCommand",
    "ArbitraryProcess",
]

DEFAULT_ALLOWED_APPLICATIONS: List[str] = [
    "notepad.exe",
    "calc.exe",
    "mspaint.exe",
    "msedge.exe",
    "chrome.exe",
    "brave.exe",
    "firefox.exe",
    "opera.exe",
    "vivaldi.exe",
    "pio.exe",
    "spotify.exe",
    "antigravity.exe",
    "explorer.exe",
    "systemsettings.exe",
]

DEFAULT_ALLOWED_SHORTCUTS: List[str] = [
    "ctrl+a",
    "ctrl+c",
    "ctrl+v",
    "ctrl+x",
    "ctrl+z",
    "ctrl+y",
    "ctrl+s",
    "ctrl+shift+s",
    "ctrl+o",
    "ctrl+n",
    "ctrl+f",
    "ctrl+l",
    "ctrl+t",
    "ctrl+w",
    "enter",
    "tab",
    "escape",
    "f5",
    "alt+f4",
]

DEFAULT_APPLICATION_ALIASES: Dict[str, str] = {
    "notepad": "notepad.exe",
    "file explorer": "explorer.exe",
    "explorer": "explorer.exe",
    "settings": "systemsettings.exe",
    "windows settings": "systemsettings.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "paint": "mspaint.exe",
}


def _default_workspace_roots() -> List[str]:
    """Return the default confinement roots for deterministic desktop file tools.

    ``SAGE_WORKSPACE_ROOTS`` (path-separated, absolute) overrides the default,
    which is a SAGE-owned directory under LocalAppData.
    """
    raw = os.environ.get("SAGE_WORKSPACE_ROOTS", "")
    if raw:
        entries = [p.strip() for p in raw.split(os.pathsep) if p.strip()]
        if entries:
            return [str(Path(p).expanduser()) for p in entries]
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return [str(Path(base) / "SAGE" / "workspace")]


def find_browseros_neo_executable() -> Optional[str]:
    """Locate BrowserOS neo executable from SAGE_BROWSER_EXE or standard install path."""
    override = os.environ.get("SAGE_BROWSER_EXE", "").strip()
    if override:
        return override
    neo = Path(os.environ.get("LOCALAPPDATA", "")) / "BrowserClaw" / "Application" / "chrome.exe"
    return str(neo) if neo.is_file() else None


class WindowsMCPConfig(BaseModel):
    """Configuration settings for deploymenttheory/windows-mcp-server integration."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    enabled: bool = Field(
        default=False,
        description="Whether Windows MCP integration is enabled. Default False.",
    )
    executable_path: Optional[str] = Field(
        default=None,
        description="Absolute path to windows-mcp-server binary.",
    )
    startup_timeout_seconds: float = Field(
        default=15.0,
        ge=1.0,
        le=120.0,
        description="Timeout for process start and MCP initialization handshake.",
    )
    request_timeout_seconds: float = Field(
        default=30.0,
        ge=1.0,
        le=300.0,
        description="Timeout for individual MCP tool calls.",
    )
    persona: str = Field(
        default="business-user",
        description="Target upstream persona baseline (default 'business-user').",
    )
    allowed_applications: List[str] = Field(
        default_factory=lambda: list(DEFAULT_ALLOWED_APPLICATIONS),
        description="Allowlist of executable binary names permitted to be launched.",
    )
    allowed_shortcuts: List[str] = Field(
        default_factory=lambda: list(DEFAULT_ALLOWED_SHORTCUTS),
        description="Strict whitelist of benign keyboard shortcuts.",
    )
    application_aliases: Dict[str, str] = Field(
        default_factory=lambda: dict(DEFAULT_APPLICATION_ALIASES),
        description="Data-driven friendly application name aliases mapped to .exe names.",
    )
    browser_executable: Optional[str] = Field(
        default=None,
        description=(
            "The browser SAGE opens pages in. SAGE opens BrowserOS neo only; set this "
            "to neo's chrome.exe when it lives somewhere other than the default. "
            "load_default() fills it in when neo is installed."
        ),
    )
    allowed_tools: List[str] = Field(
        default_factory=lambda: list(DEFAULT_ALLOWED_TOOLS),
        description="Strict whitelist of allowed tool names.",
    )
    denied_tools: List[str] = Field(
        default_factory=lambda: list(DEFAULT_DENIED_TOOLS),
        description="Strict blacklist of forbidden destructive tool names.",
    )
    require_approval_for_actions: bool = Field(
        default=True,
        description="Whether user approval is mandatory for interactive/mutating actions.",
    )
    max_restart_attempts: int = Field(
        default=3,
        ge=0,
        le=10,
        description="Maximum crash restart attempts before failing closed.",
    )
    capture_evidence: bool = Field(
        default=True,
        description="Whether to capture visual or accessibility evidence for actions.",
    )
    workspace_roots: List[str] = Field(
        default_factory=lambda: list(_default_workspace_roots()),
        description=(
            "Absolute directories the deterministic desktop file tools may read or "
            "write inside. Override with SAGE_WORKSPACE_ROOTS (path-separated)."
        ),
    )

    @classmethod
    def load_default(cls) -> "WindowsMCPConfig":
        """Load the desktop config the user saved, or a disabled default.

        Nothing enabled in the file means no desktop tools are registered, so a
        broken or absent file can never widen what SAGE may do.
        """
        path = DEFAULT_DESKTOP_CONFIG_PATH
        if not path.is_file():
            return cls(enabled=False)
        try:
            cfg = cls.model_validate(json.loads(path.read_text(encoding="utf-8")))
            if not cfg.browser_executable:
                neo = find_browseros_neo_executable()
                if neo:
                    # Every browser word means the one browser SAGE opens:
                    # BrowserOS neo. Named words resolve through the alias map,
                    # which points them all at neo's own chrome.exe.
                    aliases = dict(cfg.application_aliases)
                    for k in ("browser", "web browser", "default browser", "internet", "broswser", "browser app", "the browser"):
                        aliases[k] = neo
                    cfg = cfg.model_copy(update={"browser_executable": neo, "application_aliases": aliases})
            return cfg
        except Exception as exc:
            logger.warning("Ignoring unreadable desktop config %s: %s", path, exc)
            return cls(enabled=False)

    @field_validator("executable_path")
    @classmethod
    def validate_executable_path(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v.strip():
            path_obj = Path(v.strip())
            if not path_obj.is_absolute():
                raise ValueError(
                    f"Windows MCP executable_path must be an absolute path: '{v}'"
                )
            return str(path_obj)
        return None

    @field_validator("workspace_roots")
    @classmethod
    def validate_workspace_roots(cls, v: List[str]) -> List[str]:
        roots: List[str] = []
        for raw in v:
            if not str(raw).strip():
                continue
            path_obj = Path(str(raw).strip())
            if not path_obj.is_absolute():
                raise ValueError(f"Windows MCP workspace_roots entry must be absolute: '{raw}'")
            roots.append(str(path_obj))
        return roots
