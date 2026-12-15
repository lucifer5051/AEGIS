"""A plan may not contact anyone the user never named.

The reported failure: "Make a Word file about the launch plan and send it here"
produced an email_send step to an invented address ('user@example.com'), the
preflight denied it, and the task still ended "completed" with no file.
"""
from __future__ import annotations

import sqlite3

import pytest

from src.manager.planner import Plan, PlanValidationError, PlannedStep, StructuredPlanner
from src.tools.broker import ToolBroker
from src.tools.builtin import register_builtin_tools
from src.trust import build_trust_authority


def _broker() -> ToolBroker:
    conn = sqlite3.connect(":memory:")
    ta = build_trust_authority(conn)
    broker = ToolBroker(ta)
    register_builtin_tools(broker)
    return broker


def _plan(tool: str, arguments: dict) -> Plan:
    return Plan(
        goal="make a word file and send it here",
        rationale="test",
        steps=[
            PlannedStep(
                step_number=1,
                description="do the thing",
                tool=tool,
                arguments=arguments,
                acceptance_criteria="it happened",
            )
        ],
    )


def _planner() -> StructuredPlanner:
    return StructuredPlanner.__new__(StructuredPlanner)


def test_invented_email_recipient_is_rejected():
    planner = _planner()
    plan = _plan("email_send", {"to": "user@example.com", "subject": "Launch", "body": "hi"})
    with pytest.raises(PlanValidationError) as exc:
        planner.validate_plan(
            plan,
            _broker(),
            request_text="Make a Word file about the launch plan and send it here",
        )
    message = str(exc.value)
    assert "user@example.com" in message
    assert "generate_file" in message


def test_recipient_the_user_gave_is_allowed():
    planner = _planner()
    plan = _plan("email_send", {"to": "priya@acme.com", "subject": "Launch", "body": "hi"})
    # Broker-level validation may complain about unknown args; grounding must not.
    try:
        planner.validate_plan(
            plan,
            _broker(),
            request_text="Email priya@acme.com about the launch plan",
        )
    except PlanValidationError as exc:
        assert "priya@acme.com" not in str(exc)


def test_invented_recipient_list_entry_is_rejected():
    planner = _planner()
    plan = _plan("email_send", {"to": ["priya@acme.com", "stranger@elsewhere.org"], "subject": "Launch", "body": "hi"})
    with pytest.raises(PlanValidationError) as exc:
        planner.validate_plan(
            plan,
            _broker(),
            request_text="Email priya@acme.com the launch plan",
        )
    assert "stranger@elsewhere.org" in str(exc.value)


def test_local_delivery_tool_is_untouched_by_grounding():
    planner = _planner()
    plan = _plan("generate_file", {"path": "launch-plan.docx", "format": "docx", "title": "Launch", "content": "x"})
    try:
        planner.validate_plan(
            plan,
            _broker(),
            request_text="Make a Word file about the launch plan and send it here",
        )
    except PlanValidationError as exc:
        assert "invent" not in str(exc).lower()


def test_without_request_text_grounding_is_skipped():
    planner = _planner()
    plan = _plan("email_send", {"to": "user@example.com"})
    try:
        planner.validate_plan(plan, _broker())
    except PlanValidationError as exc:
        assert "never gave that recipient" not in str(exc)


def test_invented_phone_number_is_rejected():
    planner = _planner()
    plan = _plan("whatsapp_send", {"to": "+15550100099", "text": "hi"})
    with pytest.raises(PlanValidationError):
        planner.validate_plan(plan, _broker(), request_text="Send this on whatsapp")
