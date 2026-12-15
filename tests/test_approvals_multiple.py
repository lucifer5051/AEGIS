"""Several actions can be waiting at once, and each keeps its own decision.

The UI bug this covers: with two approvals pending there were no buttons for
them. The store must list every pending request, and deciding one must leave
the other untouched.
"""

import sqlite3
from pathlib import Path

import pytest

from src.storage.database import initialize_runtime_database
from src.trust.approval import ApprovalStore


@pytest.fixture()
def store(tmp_path: Path) -> ApprovalStore:
    db_file = tmp_path / "approvals.db"
    migrations_dir = Path(__file__).parent.parent / "migrations"
    db = initialize_runtime_database(db_file, migrations_dir=migrations_dir)
    return ApprovalStore(db)


def _request(store: ApprovalStore, target: str):
    return store.create_request(
        action_name="windows.open_web_page",
        action_risk_level="MEDIUM",
        target_resource=target,
        parameters_summary=f"actor=test target={target}",
        ttl_seconds=120,
    )


def test_two_pending_requests_are_both_listed(store: ApprovalStore) -> None:
    first = _request(store, "https://one.example")
    second = _request(store, "https://two.example")

    pending = store.list_pending()

    assert {rec.request_id for rec in pending} == {first.request_id, second.request_id}
    assert all(rec.status == "PENDING" for rec in pending)


def test_deciding_one_leaves_the_other_pending(store: ApprovalStore) -> None:
    first = _request(store, "https://one.example")
    second = _request(store, "https://two.example")

    store.approve_request(first.request_id, actor="operator")

    pending = store.list_pending()
    assert [rec.request_id for rec in pending] == [second.request_id]
    assert store.get_request(second.request_id).status == "PENDING"
    assert store.get_request(second.request_id).decision_actor is None


def test_rejecting_one_leaves_the_other_pending(store: ApprovalStore) -> None:
    first = _request(store, "https://one.example")
    second = _request(store, "https://two.example")

    store.reject_request(first.request_id, actor="operator", reason="not this one")

    assert [rec.request_id for rec in store.list_pending()] == [second.request_id]
    assert store.get_request(second.request_id).status == "PENDING"


def test_approve_all_marks_every_request(store: ApprovalStore) -> None:
    ids = [_request(store, f"https://{n}.example").request_id for n in range(3)]

    for request_id in ids:
        store.approve_request(request_id, actor="operator")

    assert store.list_pending() == []
