"""Skill Forge specification model and flat-JSON parser."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List

NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]{2,40}$")
ALLOWED_SCHEMA_TYPES = frozenset({"string", "number", "integer", "boolean", "array", "object"})
MAX_CODE_CHARS = 6000
MAX_TEST_CASES = 8


class ForgeSpecError(ValueError):
    """Raised when a model-produced ForgeSpec JSON is invalid."""


@dataclass(frozen=True)
class ForgeTestCase:
    args: Dict[str, Any]
    expected: Dict[str, Any]


@dataclass(frozen=True)
class ForgeSpec:
    name: str
    description: str
    input_schema: Dict[str, Any]
    code: str
    test_cases: List[ForgeTestCase] = field(default_factory=list)


def extract_json_object(raw_text: str) -> Dict[str, Any]:
    """Strip markdown fences / surrounding prose and parse a flat JSON object."""
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    try:
        obj = json.loads(cleaned, strict=False)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end <= start:
            raise ForgeSpecError("Response did not contain a valid JSON object.")
        try:
            obj = json.loads(cleaned[start : end + 1], strict=False)
        except json.JSONDecodeError as exc:
            raise ForgeSpecError(
                f"Response was not valid JSON ({exc.msg} at line {exc.lineno} column {exc.colno}); "
                "escape newlines inside the code string as \\n"
            ) from exc
    if not isinstance(obj, dict):
        raise ForgeSpecError("Forge spec output must be a JSON object.")
    return obj


def _validate_input_schema(schema: Any) -> Dict[str, Any]:
    if not isinstance(schema, dict):
        raise ForgeSpecError("input_schema must be a JSON object.")
    props = schema.get("properties")
    if not isinstance(props, dict):
        raise ForgeSpecError("input_schema.properties must be an object.")
    for pname, spec in props.items():
        if not isinstance(pname, str) or not pname:
            raise ForgeSpecError("input_schema property names must be non-empty strings.")
        if not isinstance(spec, dict):
            raise ForgeSpecError(f"input_schema property '{pname}' must be an object.")
        ptype = spec.get("type", "string")
        if ptype not in ALLOWED_SCHEMA_TYPES:
            raise ForgeSpecError(f"Unsupported schema type '{ptype}' for '{pname}'.")
    req = schema.get("required", [])
    if not isinstance(req, list) or not all(isinstance(r, str) for r in req):
        raise ForgeSpecError("input_schema.required must be a list of strings.")
    return {"type": "object", "properties": props, "required": req}


def parse_forge_spec(raw_text: str) -> ForgeSpec:
    """Parse and validate a ForgeSpec from model JSON output."""
    obj = extract_json_object(raw_text)

    name = str(obj.get("name", "")).strip()
    if not NAME_PATTERN.match(name):
        raise ForgeSpecError(f"Invalid skill name '{name}'; must match {NAME_PATTERN.pattern}.")

    description = str(obj.get("description", "")).strip()
    if not description:
        raise ForgeSpecError("Skill description cannot be empty.")

    code = str(obj.get("code", ""))
    if not code.strip():
        raise ForgeSpecError("Skill code cannot be empty.")
    if len(code) > MAX_CODE_CHARS:
        raise ForgeSpecError(f"Skill code exceeds {MAX_CODE_CHARS} char limit.")

    schema = _validate_input_schema(obj.get("input_schema"))

    raw_tests = obj.get("test_cases")
    if not isinstance(raw_tests, list) or not (1 <= len(raw_tests) <= MAX_TEST_CASES):
        raise ForgeSpecError(f"test_cases must be a list of 1..{MAX_TEST_CASES} objects.")

    tests: List[ForgeTestCase] = []
    for idx, tc in enumerate(raw_tests):
        if not isinstance(tc, dict) or not isinstance(tc.get("args"), dict) or not isinstance(tc.get("expected"), dict):
            raise ForgeSpecError(f"test_cases[{idx}] must have dict 'args' and dict 'expected'.")
        tests.append(ForgeTestCase(args=tc["args"], expected=tc["expected"]))

    return ForgeSpec(
        name=name,
        description=description,
        input_schema=schema,
        code=code,
        test_cases=tests,
    )
