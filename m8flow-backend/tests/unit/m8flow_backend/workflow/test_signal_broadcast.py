# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Host delivery loop acceptance tests on the pinned, unmodified core wheel."""

from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory

from integration.signal_broadcast_support import (
    exercise_broadcast,
    exercise_catalog_signal_upgrade,
    exercise_event_subprocess_broadcast,
    exercise_multifile_start_release,
    exercise_multifile_start_timer_reconciliation,
    exercise_saturated_scheduler,
    exercise_single_file_signal_start_legacy_fallback,
    exercise_start_across_published_models,
    exercise_start_delivery_retry,
    exercise_start_lifecycle,
    exercise_tenant_poll_rotation,
    exercise_unresolved_catalog_signal_upgrade,
)


@pytest.fixture(autouse=True)
def _signal_environment(app, tmp_path, monkeypatch):
    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path / "specs"))


@pytest.mark.parametrize("throw_kind", ["throw", "end"])
@pytest.mark.parametrize("catch_kind", ["catch", "boundary", "gateway"])
def test_broadcast_three_instances_and_signal_start_exactly_once(throw_kind, catch_kind):
    exercise_broadcast(throw_kind=throw_kind, catch_kind=catch_kind)


def test_celery_poller_drains_durable_broadcast_in_bounded_batches():
    exercise_broadcast(use_celery=True, limit=1)


def test_signal_throw_starts_two_published_models_exactly_once():
    exercise_start_across_published_models()


def test_failed_signal_start_delivery_retries_exactly_once():
    exercise_start_delivery_retry()


def test_catalog_signal_start_upgrade_preserves_captured_deliveries(db_engine):
    def migrate():
        scripts = ScriptDirectory(str(Path(__file__).resolve().parents[4] / "migrations"))
        revision = scripts.get_revision("catalog_managed_signal_starts").module
        with db_engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
            revision.upgrade()

    exercise_catalog_signal_upgrade(migrate)


def test_catalog_signal_start_upgrade_preserves_unresolved_releases(db_engine, caplog):
    def migrate():
        scripts = ScriptDirectory(str(Path(__file__).resolve().parents[4] / "migrations"))
        revision = scripts.get_revision("catalog_managed_signal_starts").module
        with db_engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
            revision.upgrade()

    exercise_unresolved_catalog_signal_upgrade(migrate, caplog)


@pytest.mark.parametrize("interrupting", [True, False], ids=["interrupting", "non-interrupting"])
def test_celery_broadcast_reaches_event_subprocess_in_another_instance(interrupting):
    exercise_event_subprocess_broadcast(interrupting=interrupting)


def test_busy_tenant_cannot_starve_another_tenants_signal_delivery():
    exercise_tenant_poll_rotation()


@pytest.mark.parametrize("status", ["paused", "draft", "deleted"])
def test_signal_starts_follow_model_lifecycle(status):
    exercise_start_lifecycle(status)


def test_signal_starts_follow_all_published_files_and_captured_release():
    exercise_multifile_start_release()


@pytest.mark.parametrize("definition_metadata", ["intact", "partial_digest_mismatch", "digest_mismatch", "unresolved"])
def test_timer_reconciliation_preserves_secondary_signal_start(definition_metadata, caplog):
    exercise_multifile_start_timer_reconciliation(definition_metadata)
    assert ("BPMN definition digests for published release" in caplog.text) == (definition_metadata != "intact")


def test_timer_reconciliation_falls_back_to_matching_legacy_definition():
    exercise_single_file_signal_start_legacy_fallback()


@pytest.mark.parametrize("limit", [1, 2, 3])
@pytest.mark.parametrize("use_celery", [False, True])
def test_busy_scheduler_cannot_starve_signal_deliveries(limit, use_celery):
    exercise_saturated_scheduler(limit=limit, use_celery=use_celery)
