# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""The sample-template loader must deliver a new template version to old installs.

The loader used to skip on ``template_key`` alone, so an install that already
held the V1 rows never received a corrected template -- which matters now that
the shipped templates moved from hardcoded ``M8FLOW_SECRET`` parameters to
connector profiles. These tests pin the version-aware behaviour.

Deliberately narrow: the existence check and the version constant are the whole
subject, so the DB and storage layers are stubbed rather than stood up.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from m8flow_backend.services import sample_template_loader as loader


def test_version_is_v3():
    """The shared sample-template default advances as a coordinated release."""
    assert loader.VERSION == "V3"


def test_template_version_override_is_limited_to_the_independently_updated_template():
    assert loader._template_version("recurring-timer-start-verification") == "V4"
    assert loader._template_version("demo-template") == loader.VERSION


def test_no_sample_template_uses_the_retired_smtp_operator():
    """The node-wire proxy only serves smtp/SendEmail; SendHTMLEmail fails every send."""
    import os
    import zipfile

    sample_dir = os.path.normpath(loader._SAMPLE_TEMPLATES_DIR)
    zips = [f for f in os.listdir(sample_dir) if f.endswith(".zip")]
    assert zips
    for name in zips:
        with zipfile.ZipFile(os.path.join(sample_dir, name)) as archive:
            for entry in archive.namelist():
                if entry.endswith(".bpmn"):
                    assert b"smtp/SendHTMLEmail" not in archive.read(entry), f"{name}:{entry}"


class _FakeSession:
    """Stands in for `get_session_factory()()`: records filter_by kwargs,
    returns a caller-chosen row for the existence check, and no-ops add/commit."""

    def __init__(self, result, calls):
        self._result = result
        self._calls = calls
        self.added: list = []

    def query(self, _model):
        return self

    def filter_by(self, **kwargs):
        self._calls.append(kwargs)
        return self

    def first(self):
        if callable(self._result) and not isinstance(self._result, MagicMock):
            return self._result(self._calls[-1])
        return self._result

    def add(self, instance):
        self.added.append(instance)

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


@pytest.fixture
def loader_env(tmp_path, monkeypatch):
    """Point the loader at one throwaway zip with a stubbed DB and storage."""
    import zipfile

    sample_dir = tmp_path / "sample_templates"
    sample_dir.mkdir()
    zip_path = sample_dir / "demo-template.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("process.bpmn", "<bpmn:definitions />")

    monkeypatch.setattr(loader, "_SAMPLE_TEMPLATES_DIR", str(sample_dir))
    monkeypatch.setenv("M8FLOW_LOAD_SAMPLE_TEMPLATES", "true")
    return sample_dir


def _run_loader(existing_row, calls):
    """Invoke load_sample_templates with the DB/storage boundary stubbed out.

    The loader gets its session via `get_session_factory()()` (see
    sample_template_loader.py), not a module-level `db` object -- that's the
    seam to stub here.
    """
    flask_app = MagicMock()
    flask_app.app_context.return_value.__enter__ = lambda *_: None
    flask_app.app_context.return_value.__exit__ = lambda *_: None

    added = []
    session = _FakeSession(existing_row, calls)
    with patch.object(
        loader, "resolve_default_shared_realm_tenant_id", return_value="tenant-1"
    ), patch.object(loader, "FilesystemTemplateStorageService"), patch.object(
        loader, "get_session_factory", return_value=lambda: session
    ), patch.object(loader, "TemplateModel") as template_model, patch.object(
        loader, "file_type_from_filename", return_value="bpmn"
    ):
        template_model.side_effect = lambda **kwargs: added.append(kwargs) or MagicMock()
        loader.load_sample_templates(flask_app)
    return added


def test_existence_check_includes_the_version(loader_env):
    """Without the version in the filter, a V1 row blocks V2 forever."""
    calls: list[dict] = []
    _run_loader(existing_row=None, calls=calls)

    assert calls, "the loader never queried for an existing template"
    assert calls[0]["version"] == loader.VERSION
    assert calls[0]["template_key"] == "demo-template"
    assert calls[0]["m8f_tenant_id"] == "tenant-1"


def test_template_is_loaded_when_only_an_older_version_exists(loader_env):
    """A tenant holding V2 must still receive V3."""
    calls: list[dict] = []
    # The stub answers "no row" for the V3 lookup, which is what a V2-only
    # install returns once the version is part of the filter.
    added = _run_loader(existing_row=None, calls=calls)

    assert len(added) == 1
    assert added[0]["version"] == "V3"


def test_call_activity_v7_upgrade_does_not_treat_v6_as_current(
    loader_env, monkeypatch
):
    monkeypatch.setattr(
        loader,
        "_derive_template_key",
        lambda _filename: "call-activity-data-mapping",
    )
    calls: list[dict] = []

    # Model a database containing V6 only. Its row must not satisfy the lookup
    # for V7, so the changed parent/child sample is delivered on upgrade.
    added = _run_loader(
        existing_row=lambda filters: MagicMock()
        if filters["version"] == "V6"
        else None,
        calls=calls,
    )

    assert calls[0]["version"] == "V7"
    assert calls[0]["template_key"] == "call-activity-data-mapping"
    assert len(added) == 1
    assert added[0]["version"] == "V7"


def test_template_is_skipped_when_the_same_version_exists(loader_env):
    """Re-running the loader must stay idempotent."""
    calls: list[dict] = []
    added = _run_loader(existing_row=MagicMock(), calls=calls)

    assert added == []
