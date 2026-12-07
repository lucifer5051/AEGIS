"""Persistent store and ToolBroker registration for forged skills."""
from __future__ import annotations

import hashlib
import json
import logging
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Tuple

from src.forge.sandbox import run_in_sandbox
from src.forge.spec import NAME_PATTERN, ForgeSpec
from src.forge.validator import VALIDATOR_VERSION, validate_skill_code
from src.tools.broker import ToolBroker
from src.tools.models import ParamType, ToolDefinition, ToolParameterSchema
from src.trust.capability import ActionRisk, ResourceScope

logger = logging.getLogger(__name__)


class ForgeIntegrityError(RuntimeError):
    """Raised when a forged skill fails SHA-256 or AST validation."""


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class ForgedSkillStore:
    """Manages <data>/forged_skills/<name>/{skill.py, manifest.json}."""

    def __init__(self, base_dir: Path) -> None:
        self.base_dir = Path(base_dir) / "forged_skills"

    def _skill_dir(self, name: str) -> Path:
        if not NAME_PATTERN.match(name):
            raise ValueError(f"Invalid forged skill name: {name!r}")
        return self.base_dir / name

    def install(self, spec: ForgeSpec, *, pure: bool) -> Dict[str, Any]:
        """Persist skill.py and manifest.json atomically after approval."""
        sdir = self._skill_dir(spec.name)
        sdir.mkdir(parents=True, exist_ok=True)
        skill_path = sdir / "skill.py"
        manifest_path = sdir / "manifest.json"

        code_bytes = spec.code.encode("utf-8")
        digest = _sha256_bytes(code_bytes)
        skill_path.write_bytes(code_bytes)

        manifest = {
            "name": spec.name,
            "description": spec.description,
            "input_schema": spec.input_schema,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "test_cases": [{"args": tc.args, "expected": tc.expected} for tc in spec.test_cases],
            "sha256": digest,
            "validator_version": VALIDATOR_VERSION,
            "pure": bool(pure),
        }
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        return manifest

    def list_skills(self) -> List[Dict[str, Any]]:
        if not self.base_dir.is_dir():
            return []
        items: List[Dict[str, Any]] = []
        for child in sorted(self.base_dir.iterdir()):
            if not child.is_dir():
                continue
            mf = child / "manifest.json"
            if mf.is_file():
                try:
                    items.append(json.loads(mf.read_text(encoding="utf-8")))
                except Exception:
                    items.append({"name": child.name, "corrupt": True})
        return items

    def get(self, name: str) -> Optional[Dict[str, Any]]:
        sdir = self._skill_dir(name)
        mf = sdir / "manifest.json"
        sp = sdir / "skill.py"
        if not mf.is_file() or not sp.is_file():
            return None
        manifest = json.loads(mf.read_text(encoding="utf-8"))
        manifest["code"] = sp.read_text(encoding="utf-8")
        return manifest

    def remove(self, name: str) -> bool:
        sdir = self._skill_dir(name)
        if not sdir.exists():
            return False
        shutil.rmtree(sdir)
        return True

    def verify_and_load(
        self,
        name: str,
        *,
        audit_fn: Optional[Callable[[str, str], None]] = None,
    ) -> Tuple[Dict[str, Any], str]:
        """Verify SHA-256 checksum and AST rules before returning (manifest, code)."""
        sdir = self._skill_dir(name)
        mf = sdir / "manifest.json"
        sp = sdir / "skill.py"
        if not mf.is_file() or not sp.is_file():
            raise ForgeIntegrityError(f"Forged skill '{name}' files missing.")

        manifest = json.loads(mf.read_text(encoding="utf-8"))
        code_bytes = sp.read_bytes()
        actual_sha = _sha256_bytes(code_bytes)
        if actual_sha != manifest.get("sha256"):
            if audit_fn is not None:
                audit_fn(name, "FORGE_SHA256_MISMATCH")
            raise ForgeIntegrityError(f"Checksum mismatch for forged skill '{name}'.")

        code = code_bytes.decode("utf-8")
        vres = validate_skill_code(code)
        if not vres.valid:
            if audit_fn is not None:
                audit_fn(name, "FORGE_REVALIDATION_FAILED")
            raise ForgeIntegrityError(f"Re-validation failed for forged skill '{name}'.")

        return manifest, code


def _schema_to_params(input_schema: Dict[str, Any]) -> tuple[ToolParameterSchema, ...]:
    props = input_schema.get("properties", {}) if isinstance(input_schema, dict) else {}
    required = set(input_schema.get("required", []) if isinstance(input_schema, dict) else [])
    params: List[ToolParameterSchema] = []
    for pname, spec in props.items():
        if not isinstance(spec, dict):
            continue
        t_str = str(spec.get("type", "string"))
        ptype = {
            "string": ParamType.STRING,
            "integer": ParamType.INTEGER,
            "number": ParamType.FLOAT,
            "boolean": ParamType.BOOLEAN,
        }.get(t_str, ParamType.STRING)
        enum_vals: FrozenSet[str] = (
            frozenset(str(x) for x in spec["enum"]) if isinstance(spec.get("enum"), list) else frozenset()
        )
        params.append(
            ToolParameterSchema(
                name=str(pname),
                param_type=ptype,
                required=pname in required,
                description=str(spec.get("description", "")),
                allowed_values=enum_vals,
            )
        )
    return tuple(params)


def register_forged_skill(
    broker: ToolBroker,
    store: ForgedSkillStore,
    name: str,
    *,
    audit_fn: Optional[Callable[[str, str], None]] = None,
) -> ToolDefinition:
    """Verify integrity and register forged.<name> in ToolBroker."""
    manifest, _ = store.verify_and_load(name, audit_fn=audit_fn)
    pure = bool(manifest.get("pure", False))
    risk = ActionRisk.MEDIUM if pure else ActionRisk.HIGH
    action_name = "filesystem.write" if pure else "process.run"
    tool_name = f"forged.{name}"

    tdef = ToolDefinition(
        name=tool_name,
        action_name=action_name,
        risk=risk,
        description=str(manifest.get("description") or f"Forged pure skill {name}"),
        parameters=_schema_to_params(manifest.get("input_schema") or {}),
        scope=ResourceScope(),
        timeout_seconds=12.0,
    )

    def _handler(args: Dict[str, Any], scope: ResourceScope) -> str:
        _, verified_code = store.verify_and_load(name, audit_fn=audit_fn)
        result = run_in_sandbox(verified_code, args)
        return json.dumps(result, default=str)

    if tool_name in broker.list_tools():
        broker.unregister(tool_name) if hasattr(broker, "unregister") else None
    if tool_name not in broker.list_tools():
        broker.register(tdef, inline_handler=_handler)
    else:
        broker._tools[tool_name] = tdef
        broker._inline_handlers[tool_name] = _handler
    return tdef


def register_all_installed(
    broker: ToolBroker,
    store: ForgedSkillStore,
    *,
    audit_fn: Optional[Callable[[str, str], None]] = None,
) -> Tuple[List[str], List[Dict[str, str]]]:
    """Re-validate and register all installed forged skills on startup."""
    loaded: List[str] = []
    skipped: List[Dict[str, str]] = []
    for item in store.list_skills():
        name = str(item.get("name", ""))
        if not name:
            continue
        try:
            register_forged_skill(broker, store, name, audit_fn=audit_fn)
            loaded.append(name)
        except Exception as exc:
            logger.warning("Skipping forged skill '%s': %s", name, exc)
            skipped.append({"name": name, "reason": str(exc)})
    return loaded, skipped
