"""Prompt 28 Phase 3.1: owner-facing permission levels (L1-L4)."""

from __future__ import annotations

import json

import pytest

from src.agent import permissions
from src.trust.policy import AutonomyTier, PolicyEngine


@pytest.fixture()
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("SAGE_HOME", str(tmp_path))
    return tmp_path / "data"


def test_default_level_is_2_and_file_is_written_only_on_set(data_dir):
    assert permissions.load_level().number == permissions.DEFAULT_LEVEL
    assert not (data_dir / "permission_level.json").exists()

    saved = permissions.save_level(3)
    assert saved.number == 3
    payload = json.loads((data_dir / "permission_level.json").read_text(encoding="utf-8"))
    assert payload["level"] == 3
    assert permissions.load_level().number == 3


@pytest.mark.parametrize(
    ("number", "tier"),
    [
        (1, AutonomyTier.SAFE_BOUNDED),
        (2, AutonomyTier.STRICT_MANUAL),
        (3, AutonomyTier.SUPERVISED),
        (4, AutonomyTier.FULL_BOUNDED),
    ],
)
def test_levels_map_onto_existing_trust_tiers(number, tier):
    assert permissions.get_level(number).tier is tier


@pytest.mark.parametrize("bad", [0, 5, -1, "x", None])
def test_unknown_levels_are_rejected(bad):
    with pytest.raises(permissions.PermissionLevelError):
        permissions.get_level(bad)


def test_l4_needs_the_level_name_typed():
    assert permissions.require_typed_confirmation(4, "FULL_AUTOMATION")
    assert permissions.require_typed_confirmation(4, "  full_automation ")
    assert not permissions.require_typed_confirmation(4, "yes")
    assert not permissions.require_typed_confirmation(4, "")


def test_table_lists_all_four_levels_and_capabilities():
    table = permissions.format_levels_table()
    assert len(table.splitlines()) == permissions.MAX_LEVEL + 2
    assert "L4" in table and "FULL_BOUNDED" in table
    assert "CRITICAL" in permissions.get_level(4).summary


def test_apply_level_to_authority_drives_a_real_policy_engine(data_dir):
    policy = PolicyEngine()
    permissions.save_level(1)
    applied = permissions.apply_level_to_authority(type("A", (), {"_policy": policy})())
    assert applied.number == 1
    assert policy.autonomy_tier is AutonomyTier.SAFE_BOUNDED

    permissions.save_level(4)
    permissions.apply_level_to_authority(type("A", (), {"_policy": policy})())
    assert policy.autonomy_tier is AutonomyTier.FULL_BOUNDED
