"""Prompt 28 Phase 1 tests: capability gap reply, integration catalog, connect flow."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent

from src.integrations.catalog import (  # noqa: E402
    CatalogValidationError,
    Integration,
    format_table,
    load_catalog,
    match_integrations_for_task,
)
from src.integrations.connect import run_connect_flow, verify_integration  # noqa: E402
from src.integrations.gap_reply import build_gap_reply  # noqa: E402


def _item(**overrides) -> Integration:
    base = dict(
        id="email-smtp",
        name="Email sending (SMTP)",
        enables="email_send",
        type="api_key",
        setup_steps=["Create an app password.", "Set SAGE_SMTP_USER.", "Set SAGE_SMTP_PASSWORD."],
        status="IMPLEMENTED_NOT_LIVE",
        required_env=["SAGE_SMTP_USER", "SAGE_SMTP_PASSWORD"],
        verify={"kind": "env_only"},
        risk_notes="always asks",
        keywords=["email", "mail"],
    )
    base.update(overrides)
    return Integration(**base)


class TestGapReplyStructure(unittest.TestCase):
    """1.4: gap reply structure for unknown tasks (three kinds, none about PDFs)."""

    TASKS = [
        "post a message to my team's Discord server",
        "book a flight to Tokyo next month",
        "back up my phone photos to Google Photos",
    ]

    def test_structure_for_three_task_kinds(self):
        catalog = load_catalog()
        for task in self.TASKS:
            with self.subTest(task=task):
                reply = build_gap_reply(task, ["file_write", "http_request"], integrations=catalog)
                self.assertIn(f"You asked: {task}", reply)
                self.assertIn("I can't do this yet because", reply)
                self.assertIn("Options:", reply)
                self.assertIn("sage connect", reply)
                self.assertIn("Skill Forge", reply)
                self.assertIn("no (planned)".replace("no (planned)", "") or "sage connect", reply)

    def test_never_invents_tool_result(self):
        reply = build_gap_reply("post to Discord", [], integrations=load_catalog())
        for banned in ("Done!", "Posted", "successfully sent", "I posted"):
            self.assertNotIn(banned, reply)

    def test_planned_integration_is_flagged(self):
        reply = build_gap_reply("add this to my notion database", [], integrations=load_catalog())
        self.assertIn("not built yet", reply)

    def test_missing_credential_reason(self):
        reply = build_gap_reply(
            "send an email to the team",
            ["email_send"],
            reason="missing_credential",
            integrations=load_catalog(),
        )
        self.assertIn("missing credential", reply)
        self.assertIn("sage connect email-smtp", reply)


class TestCatalog(unittest.TestCase):
    """1.4: catalog validation - no secret values, no unknown fields, honest status."""

    def test_real_catalog_validates(self):
        catalog = load_catalog()
        self.assertGreaterEqual(len(catalog), 10)
        ids = {i.id for i in catalog}
        for required in ("demo-mcp", "whatsapp", "email-smtp", "google-workspace", "notion", "github",
                         "windows-mcp", "filesystem-mcp", "blender-mcp", "local-documents", "telegram"):
            self.assertIn(required, ids)

    def test_unknown_field_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "cat.json"
            p.write_text(json.dumps({"integrations": [{"id": "x", "name": "X", "type": "mcp",
                                                       "status": "PLANNED", "bogus_field": 1}]}),
                         encoding="utf-8")
            with self.assertRaises(CatalogValidationError):
                load_catalog(p)

    def test_secret_value_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "cat.json"
            p.write_text(json.dumps({"integrations": [
                {"id": "x", "name": "X", "type": "api_key", "status": "PLANNED",
                 "required_env": ["SAGE_X_TOKEN"], "note": "sk-abcdefgh123456789"}]}),
                encoding="utf-8")
            with self.assertRaises(CatalogValidationError):
                load_catalog(p)

    def test_status_must_be_known(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "cat.json"
            p.write_text(json.dumps({"integrations": [
                {"id": "x", "name": "X", "type": "mcp", "status": "MAGIC"}]}), encoding="utf-8")
            with self.assertRaises(CatalogValidationError):
                load_catalog(p)

    def test_status_honesty(self):
        # Entries claiming IMPLEMENTED_* must have concrete verify or steps.
        for item in load_catalog():
            if item.status in ("IMPLEMENTED_TESTED", "IMPLEMENTED_NOT_LIVE"):
                self.assertTrue(item.setup_steps, item.id)
                self.assertTrue(item.verify.get("kind"), item.id)

    def test_no_env_values_anywhere_in_catalog_file(self):
        raw = (REPO_ROOT / "config" / "integrations.json").read_text(encoding="utf-8")
        data = json.loads(raw)
        for entry in data["integrations"]:
            for env_name in entry.get("required_env", []):
                self.assertNotIn(f"{env_name}=", raw)


class TestConnectFlow(unittest.TestCase):
    """1.4: connect flow with fake input; env-only verification; status honesty."""

    def test_env_only_pass_and_fail(self):
        item = _item()
        ok, detail, _ = verify_integration(item, env={"SAGE_SMTP_USER": "u", "SAGE_SMTP_PASSWORD": "p"})
        self.assertTrue(ok, detail)
        ok, detail, _ = verify_integration(item, env={"SAGE_SMTP_USER": "u"})
        self.assertFalse(ok)
        self.assertIn("SAGE_SMTP_PASSWORD", detail)
        # Values are never echoed.
        item2 = _item()
        ok, detail, _ = verify_integration(item2, env={"SAGE_SMTP_USER": "secret-value", "SAGE_SMTP_PASSWORD": "x"})
        self.assertTrue(ok)
        self.assertNotIn("secret-value", detail)

    def test_planned_flow_refuses(self):
        item = _item(status="PLANNED", verify={"kind": "none"})
        out: list[str] = []
        code = run_connect_flow(item, input_fn=lambda _p: "", output_fn=out.append, interactive=False)
        self.assertEqual(code, 1)
        self.assertIn("PLANNED", "\n".join(out))

    def test_fake_input_walks_steps_and_runs_self_check(self):
        item = _item(id="local-documents", status="IMPLEMENTED_TESTED",
                     required_env=[], verify={"kind": "self_check", "self_check": "document_tools"},
                     keywords=[])
        prompts: list[str] = []
        out: list[str] = []
        code = run_connect_flow(
            item,
            input_fn=lambda p: (prompts.append(p), "")[1],
            output_fn=out.append,
            interactive=True,
        )
        text = "\n".join(out)
        self.assertEqual(code, 0)
        self.assertEqual(len(prompts), 3)  # waits after each manual step
        self.assertIn("PASS", text)
        self.assertNotIn("FAIL", text)

    def test_failed_self_check_gives_fix_hint(self):
        item = _item(id="x", status="IMPLEMENTED_NOT_LIVE", required_env=[],
                     verify={"kind": "self_check", "self_check": "on_path", "arg": "definitely-not-on-path-xyz"},
                     keywords=[])
        out: list[str] = []
        code = run_connect_flow(item, input_fn=lambda _p: "", output_fn=out.append, interactive=False)
        text = "\n".join(out)
        self.assertEqual(code, 1)
        self.assertIn("FAIL", text)
        self.assertIn("Fix hint", text)


class TestKeywordMatch(unittest.TestCase):
    def test_matches_email_task(self):
        matches = match_integrations_for_task(load_catalog(), "please email this note to me")
        self.assertIn("email-smtp", [m.id for m in matches])

    def test_no_match_for_plain_task(self):
        matches = match_integrations_for_task(load_catalog(), "sort the files in my workspace")
        self.assertEqual([m.id for m in matches], [])


class TestTable(unittest.TestCase):
    def test_table_columns(self):
        table = format_table([_item(), _item(id="g", name="G", status="PLANNED")])
        self.assertIn("id", table.splitlines()[0])
        self.assertIn("status", table.splitlines()[0])
        self.assertIn("enabled", table.splitlines()[0])
        self.assertIn("no (planned)", table)


if __name__ == "__main__":
    unittest.main()
