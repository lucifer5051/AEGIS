"""Tests for Prompt 13 redo bug-fixes: R1 (context from memory) and R2 (signature inspection).

Existing tests that the new code must still satisfy live in test_whatsapp_prompt12.py.
This file covers the six NEW behaviours from the spec.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock

import pytest

from src.gateway.drafts import DraftContext, DraftManager, DraftResult
from src.security.contact_key_store import ContactKeyStore
from src.storage.database import initialize_runtime_database

CANONICAL_PN = "919876500001@s.whatsapp.net"
CANARY_PN = "919876500002@s.whatsapp.net"   # second contact for isolation test
MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"


@pytest.fixture
def db_setup(tmp_path):
    db_file = tmp_path / "test_redo.db"
    conn = initialize_runtime_database(db_file, migrations_dir=MIGRATIONS_DIR)
    key_store = ContactKeyStore(conn)
    now_iso = datetime.now(timezone.utc).isoformat()
    with conn:
        conn.execute(
            "INSERT INTO whatsapp_contact_settings (contact_jid, label, style_mode, updated_at) "
            "VALUES (?, ?, ?, ?)",
            (CANONICAL_PN, "Alice", "normal", now_iso),
        )
        conn.execute(
            "INSERT INTO whatsapp_contact_settings (contact_jid, label, style_mode, updated_at) "
            "VALUES (?, ?, ?, ?)",
            (CANARY_PN, "Bob", "normal", now_iso),
        )
    yield conn, key_store
    conn.close()


# ---------------------------------------------------------------------------
# Minimal in-memory contact-memory store that satisfies the DraftManager API
# ---------------------------------------------------------------------------

class FakeContactMemoryStore:
    """In-process dict-backed store; never touches the DB.  Rejects cross-contact queries."""

    def __init__(self):
        # {(contact_jid, record_id): content_dict}
        self._data: Dict[tuple, Dict[str, Any]] = {}
        self.retrieve_calls: List[tuple] = []

    def store_memory(self, contact_jid: str, record_type: str, content: dict, record_id: str = None):
        key = (contact_jid, record_id or "auto")
        self._data[key] = content

    def retrieve_memory(self, contact_jid: str, record_id: str) -> Optional[dict]:
        self.retrieve_calls.append((contact_jid, record_id))
        raw = self._data.get((contact_jid, record_id))
        if raw is None:
            return None
        return {"content": raw}


# ==============================================================================
# Spec (a): redo after simulated restart — empty cache — recovers real inbound text
# ==============================================================================

def test_r1_redo_after_restart_uses_encrypted_memory(db_setup):
    conn, key_store = db_setup
    real_text = "Hey, can we meet tomorrow at noon?"

    mem_store = FakeContactMemoryStore()

    class RecordingProvider:
        def draft(self, ctx, owner_instruction=None, force_mode=None):
            RecordingProvider.last_ctx = ctx
            return DraftResult(text="Sure, sounds good!", effective_mode=ctx.style_mode)

    # First DraftManager — normal path, populates both cache and memory
    dm1 = DraftManager(conn, key_store, draft_provider=RecordingProvider(), contact_memory_store=mem_store)
    created = dm1.create_draft_for_inbound(CANONICAL_PN, "msg-restart-01", real_text)
    d_id = created["draft_id"]

    # Simulate restart: new DraftManager instance with empty cache
    dm2 = DraftManager(conn, key_store, draft_provider=RecordingProvider(), contact_memory_store=mem_store)
    # Cache is empty on new instance — confirm
    assert dm2._inbound_text_cache == {}

    ok, err, card = dm2.redo_draft(d_id, "shorter")
    assert ok is True, f"Redo failed: {err}"
    assert RecordingProvider.last_ctx.inbound_text == real_text
    assert real_text in card


# ==============================================================================
# Spec (b): redo ctx contains no data from another contact (canary test)
# ==============================================================================

def test_r1_redo_no_cross_contact_data(db_setup):
    conn, key_store = db_setup
    text_alice = "Alice's private message"
    text_bob = "Bob's separate message"

    mem_store = FakeContactMemoryStore()

    class CapturingProvider:
        contexts: List[DraftContext] = []
        def draft(self, ctx, owner_instruction=None, force_mode=None):
            CapturingProvider.contexts.append(ctx)
            return DraftResult(text="Reply", effective_mode=ctx.style_mode)

    dm = DraftManager(conn, key_store, draft_provider=CapturingProvider(), contact_memory_store=mem_store)

    # Create drafts for both contacts
    r1 = dm.create_draft_for_inbound(CANONICAL_PN, "msg-alice-1", text_alice)
    r2 = dm.create_draft_for_inbound(CANARY_PN, "msg-bob-1", text_bob)
    d_id_alice = r1["draft_id"]

    # Simulate restart
    dm2 = DraftManager(conn, key_store, draft_provider=CapturingProvider(), contact_memory_store=mem_store)
    CapturingProvider.contexts.clear()

    ok, err, card = dm2.redo_draft(d_id_alice, "shorter")
    assert ok is True
    # Only one provider call; context must be scoped to Alice
    assert len(CapturingProvider.contexts) == 1
    ctx = CapturingProvider.contexts[0]
    assert ctx.contact_jid == CANONICAL_PN
    assert ctx.inbound_text == text_alice
    # Bob's text must not appear anywhere
    assert text_bob not in ctx.inbound_text
    # Verify memory store only looked up Alice's JID
    for jid, _ in mem_store.retrieve_calls:
        assert jid == CANONICAL_PN


# ==============================================================================
# Spec (c): inbound message missing in memory => context_unavailable, old draft retained
# ==============================================================================

def test_r1_missing_inbound_returns_context_unavailable(db_setup):
    conn, key_store = db_setup

    class SimpleProvider:
        def draft(self, ctx, owner_instruction=None, force_mode=None):
            return DraftResult(text="Original.", effective_mode="normal")

    # No memory store at all — redo must fail with context_unavailable
    dm = DraftManager(conn, key_store, draft_provider=SimpleProvider())
    created = dm.create_draft_for_inbound(CANONICAL_PN, "msg-no-mem-01", "What's up?")
    d_id = created["draft_id"]

    # Simulate restart: new instance, no memory store, empty cache
    dm2 = DraftManager(conn, key_store, draft_provider=SimpleProvider())
    ok, err, card = dm2.redo_draft(d_id, "shorter")
    assert ok is False
    assert "context_unavailable" in err
    # Old draft text unchanged
    assert dm2.decrypt_draft(d_id) == "Original."
    assert dm2.get_draft(d_id)["edit_count"] == 0


# ==============================================================================
# Spec (d): provider raises TypeError internally => generation_failed, one call only
# ==============================================================================

def test_r2_internal_type_error_is_generation_failed(db_setup):
    conn, key_store = db_setup
    call_count = [0]
    should_raise = [False]
    mem_store = FakeContactMemoryStore()

    class TypeErrorProvider:
        def draft(self, ctx, owner_instruction=None, force_mode=None):
            call_count[0] += 1
            if should_raise[0]:
                raise TypeError("internal bug: bad argument type")
            return DraftResult(text="Original draft.", effective_mode=ctx.style_mode)

    dm = DraftManager(conn, key_store, draft_provider=TypeErrorProvider(), contact_memory_store=mem_store)
    created = dm.create_draft_for_inbound(CANONICAL_PN, "msg-te-01", "Hello!")
    d_id = created["draft_id"]

    # Now make provider raise internally on redo
    should_raise[0] = True
    call_count[0] = 0

    ok, err, card = dm.redo_draft(d_id, "shorter")
    assert ok is False
    assert "generation_failed" in err
    # Exactly one provider call — no silent double-call
    assert call_count[0] == 1
    # Draft unchanged
    assert dm.decrypt_draft(d_id) == "Original draft."


# ==============================================================================
# Spec (e): provider without new params + instruction => provider_unsupported
# ==============================================================================

def test_r2_legacy_provider_plus_instruction_is_provider_unsupported(db_setup):
    conn, key_store = db_setup
    call_count = [0]
    mem_store = FakeContactMemoryStore()

    class LegacyProvider:
        """Only accepts (ctx) — no owner_instruction / force_mode."""
        def draft(self, ctx):
            call_count[0] += 1
            return DraftResult(text="Legacy reply.", effective_mode="normal")

    dm = DraftManager(conn, key_store, draft_provider=LegacyProvider(), contact_memory_store=mem_store)
    assert dm._provider_accepts_instruction is False

    created = dm.create_draft_for_inbound(CANONICAL_PN, "msg-leg-01", "Hey!")
    d_id = created["draft_id"]

    # With instruction: must refuse, zero provider calls
    call_count[0] = 0
    ok, err, card = dm.redo_draft(d_id, "shorter")
    assert ok is False
    assert "provider_unsupported" in err
    assert call_count[0] == 0

    # With force_mode only: must also refuse
    ok2, err2, _ = dm.redo_draft(d_id, force_mode="banter")
    assert ok2 is False
    assert "provider_unsupported" in err2
    assert call_count[0] == 0

    # Without instruction or force_mode: should call provider once
    ok3, err3, card3 = dm.redo_draft(d_id, owner_instruction=None, force_mode=None)
    assert ok3 is True
    assert call_count[0] == 1


# ==============================================================================
# Spec (f): instruction and force_mode reach the provider unchanged
# ==============================================================================

def test_r2_instruction_and_force_mode_reach_provider(db_setup):
    conn, key_store = db_setup
    mem_store = FakeContactMemoryStore()
    received = {}

    class ModernProvider:
        def draft(self, ctx, owner_instruction=None, force_mode=None):
            received["owner_instruction"] = owner_instruction
            received["force_mode"] = force_mode
            return DraftResult(text="Modern reply.", effective_mode=force_mode or ctx.style_mode)

    dm = DraftManager(conn, key_store, draft_provider=ModernProvider(), contact_memory_store=mem_store)
    created = dm.create_draft_for_inbound(CANONICAL_PN, "msg-mod-01", "What time?")
    d_id = created["draft_id"]

    ok, err, card = dm.redo_draft(d_id, owner_instruction="say it in Hindi", force_mode="banter")
    assert ok is True
    assert received["owner_instruction"] == "say it in Hindi"
    assert received["force_mode"] == "banter"
