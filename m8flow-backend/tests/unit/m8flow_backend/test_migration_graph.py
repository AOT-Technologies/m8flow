# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Regression coverage for the deployed Alembic merge topology."""

from __future__ import annotations

from pathlib import Path

from alembic.script import ScriptDirectory

_MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "migrations"
_PREVIOUS_HEAD = "b6c7d8e9f0a1"
_SIGNAL_START_HEAD = "host_signal_start_backfill"
_RETRY_HEAD = "core_task_retry_attempt"
_CATALOG_SIGNAL_HEAD = "catalog_managed_signal_starts"
_TASK_SEARCH_HEAD = "task_search_variables"
_CANCELLATION = "process_instance_cancellation"
_HEAD = "task_current_membership"
_CORE_RELEASE_REVISIONS = {
    "core_conditional_start_schema", "core_signal_start_progress", _SIGNAL_START_HEAD,
    "task_assignment", _RETRY_HEAD, _CATALOG_SIGNAL_HEAD, _TASK_SEARCH_HEAD,
}
_FINAL_REVISIONS = {
    "merge_message_run_stats", "d8e9f0a1b2c3", "merge_message_error_timestamp",
    "a3f4e5d6c7b8", "b6c7d8e9f0a1", "merge_message_runtime_schema",
    "persistent_data_stores", *_CORE_RELEASE_REVISIONS, _CANCELLATION, _HEAD,
}


def _required_revisions(script: ScriptDirectory, start: str) -> set[str]:
    """Return revisions an upgrade to the head must apply from ``start``."""
    current_ancestors = {
        revision.revision for revision in script.walk_revisions(base="base", head=start)
    }
    required: set[str] = set()
    pending = [_HEAD]
    while pending:
        revision_id = pending.pop()
        if revision_id in current_ancestors or revision_id in required:
            continue
        required.add(revision_id)
        node = script.get_revision(revision_id)
        parents = node.down_revision
        pending.extend(
            parents if isinstance(parents, tuple) else (parents,) if parents else ()
        )
    return required


def test_deployed_merge_ancestry_is_preserved_and_cleanup_is_reachable():
    script = ScriptDirectory(str(_MIGRATIONS_DIR))

    assert script.get_heads() == [_HEAD]
    all_revisions = [
        revision.revision for revision in script.walk_revisions(base="base", head=_HEAD)
    ]
    assert len(all_revisions) == len(set(all_revisions))
    assert "d1e2f3a4b5c6" in all_revisions
    assert _PREVIOUS_HEAD in all_revisions

    # These are the two heads that existed when the NATS and external-form
    # migrations were deployed. Both must reach the single current head.
    for start in ("a1b2c3d4e5f6", "7d4b1e9c3a20"):
        required = _required_revisions(script, start)
        assert _HEAD in required
        assert "f3243241c342" in required
        assert "d4e5f6a7b8c9" in required
        assert "c4d5e6f7a8b9" in required

    # A database already stamped at the original merge revision must still
    # receive the cleanup branch after the ancestry correction.
    from_old_merge = _required_revisions(script, "f3243241c342")
    assert "d4e5f6a7b8c9" in from_old_merge
    assert _HEAD in from_old_merge

    # Both feature branches must be reachable from the common host history.
    assert _required_revisions(script, "f7a8b9c0d1e2") == {
        "fa8b9c0d1e2f",
        "fbcad9e02138",
        "e2f3a4b5c6d7",
        "e1f2a3b4c5d6",
        "b603fd822b22",
        "9f2c6d4b8e71",
        "c81d2e3f4a56",
        "core_message_schema",
        "merge_message_host_heads",
        "c7e9a1b3d5f7",
        "merge_message_nats_permissions",
        "e9c4b2a71f53",
    } | _FINAL_REVISIONS
    assert _required_revisions(script, "fa8b9c0d1e2f") == {
        "d1e2f3a4b5c6",
        "d2f4a6b8c0e1",
        "e3f5a7c9d1b2",
        "f7a8b9c0d1e2",
        "fbcad9e02138",
        "e2f3a4b5c6d7",
        "e1f2a3b4c5d6",
        "b603fd822b22",
        "9f2c6d4b8e71",
        "c81d2e3f4a56",
        "core_message_schema",
        "merge_message_host_heads",
        "c7e9a1b3d5f7",
        "merge_message_nats_permissions",
        "e9c4b2a71f53",
    } | _FINAL_REVISIONS

    # Keep the upgrade paths for databases already stamped on either branch.
    assert _required_revisions(script, "fbcad9e02138") == {
        "e2f3a4b5c6d7",
        "e1f2a3b4c5d6",
        "b603fd822b22",
        "9f2c6d4b8e71",
        "c81d2e3f4a56",
        "core_message_schema",
        "merge_message_host_heads",
        "c7e9a1b3d5f7",
        "merge_message_nats_permissions",
        "e9c4b2a71f53",
    } | _FINAL_REVISIONS
    assert _required_revisions(script, "e2f3a4b5c6d7") == {
        "d2f4a6b8c0e1",
        "e3f5a7c9d1b2",
        "f7a8b9c0d1e2",
        "fa8b9c0d1e2f",
        "fbcad9e02138",
        "e1f2a3b4c5d6",
        "b603fd822b22",
        "9f2c6d4b8e71",
        "c81d2e3f4a56",
        "core_message_schema",
        "merge_message_host_heads",
        "c7e9a1b3d5f7",
        "merge_message_nats_permissions",
        "e9c4b2a71f53",
    } | _FINAL_REVISIONS
    assert _required_revisions(script, "b603fd822b22") == {
        "e2f3a4b5c6d7",
        "9f2c6d4b8e71",
        "c81d2e3f4a56",
        "core_message_schema",
        "merge_message_host_heads",
        "c7e9a1b3d5f7",
        "merge_message_nats_permissions",
        "e9c4b2a71f53",
    } | _FINAL_REVISIONS
    assert _required_revisions(script, "9f2c6d4b8e71") == {
        "e1f2a3b4c5d6",
        "b603fd822b22",
        "c81d2e3f4a56",
        "core_message_schema",
        "merge_message_host_heads",
        "c7e9a1b3d5f7",
        "merge_message_nats_permissions",
        "e9c4b2a71f53",
    } | _FINAL_REVISIONS


def test_upgrade_paths_from_both_previous_heads():
    script = ScriptDirectory(str(_MIGRATIONS_DIR))
    assert _required_revisions(script, "c81d2e3f4a56") == {
        "core_message_schema",
        "merge_message_host_heads",
        "c7e9a1b3d5f7",
        "merge_message_nats_permissions",
        "e9c4b2a71f53",
    } | _FINAL_REVISIONS
    assert _required_revisions(script, "core_message_schema") == {
        "e1f2a3b4c5d6",
        "b603fd822b22",
        "e2f3a4b5c6d7",
        "9f2c6d4b8e71",
        "c81d2e3f4a56",
        "merge_message_host_heads",
        "c7e9a1b3d5f7",
        "merge_message_nats_permissions",
        "e9c4b2a71f53",
    } | _FINAL_REVISIONS


def test_new_main_and_message_heads_converge():
    script = ScriptDirectory(str(_MIGRATIONS_DIR))
    assert _required_revisions(script, "merge_message_host_heads") == {
        "c7e9a1b3d5f7",
        "merge_message_nats_permissions",
        "e9c4b2a71f53",
    } | _FINAL_REVISIONS
    assert _required_revisions(script, "c7e9a1b3d5f7") == {
        "core_message_schema",
        "merge_message_host_heads",
        "merge_message_nats_permissions",
        "e9c4b2a71f53",
    } | _FINAL_REVISIONS


def test_message_and_error_timestamp_heads_converge():
    script = ScriptDirectory(str(_MIGRATIONS_DIR))
    assert _required_revisions(script, "merge_message_run_stats") == {
        *_FINAL_REVISIONS - {"merge_message_run_stats"},
    }
    assert _required_revisions(script, "d8e9f0a1b2c3") == {
        "core_message_schema",
        "merge_message_host_heads",
        "merge_message_nats_permissions",
        *_FINAL_REVISIONS - {"d8e9f0a1b2c3"},
    }


def test_upstream_runtime_and_previous_message_heads_converge():
    script = ScriptDirectory(str(_MIGRATIONS_DIR))
    assert _required_revisions(script, "merge_message_error_timestamp") == {
        "a3f4e5d6c7b8", "b6c7d8e9f0a1", "merge_message_runtime_schema",
        "persistent_data_stores", *_CORE_RELEASE_REVISIONS, _CANCELLATION, _HEAD,
    }
    assert _required_revisions(script, "merge_message_runtime_schema") == {
        "persistent_data_stores", *_CORE_RELEASE_REVISIONS, _CANCELLATION, _HEAD,
    }
    assert _required_revisions(script, "b6c7d8e9f0a1") == {
        "core_message_schema", "merge_message_host_heads", "merge_message_nats_permissions",
        "merge_message_run_stats", "merge_message_error_timestamp", "merge_message_runtime_schema",
        "persistent_data_stores", *_CORE_RELEASE_REVISIONS, _CANCELLATION, _HEAD,
    }


def test_core_upgrade_preserves_the_installed_data_store_revision():
    script = ScriptDirectory(str(_MIGRATIONS_DIR))
    assert _required_revisions(script, "persistent_data_stores") == {*_CORE_RELEASE_REVISIONS, _CANCELLATION, _HEAD}


def test_main_core_heads_upgrade_to_catalog_managed_signal_starts():
    script = ScriptDirectory(str(_MIGRATIONS_DIR))
    assert script.get_revision(_SIGNAL_START_HEAD).down_revision == "core_signal_start_progress"
    assert _required_revisions(script, "core_signal_start_progress") == {
        _SIGNAL_START_HEAD, "task_assignment", _RETRY_HEAD, _CATALOG_SIGNAL_HEAD,
        _TASK_SEARCH_HEAD, _CANCELLATION, _HEAD,
    }
    assert _required_revisions(script, _SIGNAL_START_HEAD) == {
        "task_assignment", _RETRY_HEAD, _CATALOG_SIGNAL_HEAD, _TASK_SEARCH_HEAD, _CANCELLATION, _HEAD,
    }
    assert script.get_revision(_RETRY_HEAD).down_revision == "task_assignment"
    assert script.get_revision(_CATALOG_SIGNAL_HEAD).down_revision == _RETRY_HEAD
    assert _required_revisions(script, _RETRY_HEAD) == {
        _CATALOG_SIGNAL_HEAD, _TASK_SEARCH_HEAD, _CANCELLATION, _HEAD,
    }


def test_task_search_cancellation_then_membership_upgrade_the_catalog_signal_head():
    script = ScriptDirectory(str(_MIGRATIONS_DIR))
    assert script.get_revision(_TASK_SEARCH_HEAD).down_revision == _CATALOG_SIGNAL_HEAD
    assert script.get_revision(_CANCELLATION).down_revision == _TASK_SEARCH_HEAD
    assert script.get_revision(_HEAD).down_revision == _CANCELLATION
    assert _required_revisions(script, _CATALOG_SIGNAL_HEAD) == {
        _TASK_SEARCH_HEAD, _CANCELLATION, _HEAD,
    }
