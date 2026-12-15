"""Strict MCP Server Registry loaded from example + optional user config."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

FORBIDDEN_SHELL_COMMANDS = frozenset({
    "cmd",
    "cmd.exe",
    "powershell",
    "powershell.exe",
    "pwsh",
    "pwsh.exe",
    "bash",
    "bash.exe",
    "sh",
    "wscript",
    "wscript.exe",
    "cscript",
    "cscript.exe",
    "mshta",
    "mshta.exe",
})


class MCPConfigError(ValueError):
    """Raised when MCP server configuration is invalid or unsafe."""


class MCPServerConfig(BaseModel):
    """Strict, fail-closed definition of an external stdio MCP server."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1, pattern=r"^[a-z][a-z0-9_-]*$")
    command: str = Field(min_length=1)
    args: List[str] = Field(default_factory=list)
    env_allow: List[str] = Field(default_factory=list)
    enabled: bool = Field(default=False)
    tools_allow: List[str] = Field(default_factory=list)
    tools_deny: List[str] = Field(default_factory=list)
    risk_overrides: Dict[str, str] = Field(default_factory=dict)
    description: str = Field(default="")

    @field_validator("command")
    @classmethod
    def validate_command(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("MCP command cannot be empty.")
        base = Path(cleaned).name.lower()
        if base in FORBIDDEN_SHELL_COMMANDS:
            raise ValueError(f"Shell command '{base}' is forbidden as an MCP server.")
        return cleaned

    @field_validator("risk_overrides")
    @classmethod
    def validate_risk_overrides(cls, v: Dict[str, str]) -> Dict[str, str]:
        valid = {"LOW", "MEDIUM", "HIGH", "CRITICAL"}
        out: Dict[str, str] = {}
        for k, lvl in v.items():
            up = str(lvl).upper()
            if up not in valid:
                raise ValueError(f"Invalid risk override '{lvl}' for tool '{k}'.")
            out[k] = up
        return out


def _validate_command_path(cmd: str, base_dirs: List[Path]) -> None:
    p = Path(cmd)
    if p.is_absolute() or (len(p.parts) == 1 and "\\" not in cmd and "/" not in cmd):
        return
    if ".." in p.parts:
        raise MCPConfigError(f"Relative MCP command path cannot contain '..': {cmd!r}")
    for bdir in base_dirs:
        try:
            resolved = (bdir / p).resolve()
            resolved.relative_to(bdir.resolve())
            return
        except ValueError:
            continue
    raise MCPConfigError(f"Relative MCP command path escapes allowed directories: {cmd!r}")


class MCPRegistry:
    """Loads and validates MCP server configs from project example + user override."""

    def __init__(self, servers: Optional[Dict[str, MCPServerConfig]] = None) -> None:
        self._servers: Dict[str, MCPServerConfig] = dict(servers or {})

    @classmethod
    def load(
        cls,
        *,
        example_path: Optional[Path] = None,
        user_path: Optional[Path] = None,
        project_root: Optional[Path] = None,
    ) -> "MCPRegistry":
        root = project_root or Path(__file__).resolve().parent.parent.parent
        ex = example_path or (root / "config" / "mcp_servers.example.json")
        usr = user_path or (Path.home() / ".aegis" / "mcp_servers.json")
        allowed_dirs = [root.resolve(), (Path.home() / ".aegis").resolve()]

        servers: Dict[str, MCPServerConfig] = {}
        for cfg_file in (ex, usr):
            if not cfg_file.exists():
                continue
            try:
                raw = json.loads(cfg_file.read_text(encoding="utf-8"))
            except Exception as exc:
                raise MCPConfigError(f"Invalid JSON in MCP config '{cfg_file}': {exc}") from exc
            if not isinstance(raw, dict) or "servers" not in raw or not isinstance(raw["servers"], list):
                raise MCPConfigError(f"MCP config '{cfg_file}' must have a 'servers' list.")
            for item in raw["servers"]:
                try:
                    sc = MCPServerConfig.model_validate(item)
                except Exception as exc:
                    raise MCPConfigError(f"Invalid MCP server entry in '{cfg_file}': {exc}") from exc
                _validate_command_path(sc.command, allowed_dirs)
                args = list(sc.args)
                for idx, arg in enumerate(args):
                    if not arg or arg.startswith("-"):
                        continue
                    candidate = Path(arg)
                    if candidate.is_absolute():
                        continue
                    if ".." in candidate.parts:
                        raise MCPConfigError(f"Relative MCP argument path cannot contain '..': {arg!r}")
                    resolved = (root / candidate).resolve()
                    if resolved.exists() and resolved.is_file():
                        args[idx] = str(resolved)
                if args != list(sc.args):
                    sc = sc.model_copy(update={"args": args})
                servers[sc.name] = sc
        return cls(servers)

    def list_servers(self, *, enabled_only: bool = False) -> List[MCPServerConfig]:
        vals = list(self._servers.values())
        if enabled_only:
            vals = [s for s in vals if s.enabled]
        return vals

    def get(self, name: str) -> Optional[MCPServerConfig]:
        return self._servers.get(name)
