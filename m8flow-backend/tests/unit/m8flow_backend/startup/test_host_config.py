# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Host boot config: permissions already load via identity; templates dir and
SQL echo must be copied from env into the rewrite's own seams (flask config /
create_engine), not left as never-wired overlay helpers."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest

from m8flow_backend import identity
from m8flow_backend.db import get_engine, reset_engine


def test_packaged_permissions_yml_is_the_import_yaml_default():
    """RBAC is not a live gap: import_yaml's default path is the packaged file,
    independent of the overlay flask-config helper."""
    path = Path(identity.Path_from_package())
    assert path.is_file()
    assert path.name == "m8flow.yml"
    text = path.read_text(encoding="utf-8")
    assert '"editor":' in text
    assert '"reviewer":' in text


def test_create_app_copies_templates_storage_dir_from_env(db_engine, monkeypatch, tmp_path):
    templates = str(tmp_path / "templates")
    monkeypatch.setenv("M8FLOW_TEMPLATES_STORAGE_DIR", templates)
    from m8flow_backend.app import create_app

    application = create_app()
    assert application.app.config.get("M8FLOW_TEMPLATES_STORAGE_DIR") == templates


def test_create_app_warns_about_legacy_spiff_env_vars(db_engine, monkeypatch, caplog):
    monkeypatch.setenv("SPIFFWORKFLOW_BACKEND_WSGI_PATH_PREFIX", "/api")
    from m8flow_backend.app import create_app

    with caplog.at_level("WARNING", logger="m8flow_backend.app"):
        create_app()
    assert "SPIFFWORKFLOW_BACKEND_WSGI_PATH_PREFIX" in caplog.text


def test_template_storage_falls_back_to_bpmn_dir_from_env(monkeypatch, tmp_path):
    from flask import Flask

    from m8flow_backend.services.template_storage_service import FilesystemTemplateStorageService

    monkeypatch.setenv("M8FLOW_BACKEND_BPMN_SPEC_ABSOLUTE_DIR", str(tmp_path))
    with Flask(__name__).app_context():
        assert FilesystemTemplateStorageService._get_base_dir() == str(tmp_path / "m8flow-templates")


def test_get_engine_honors_sqlalchemy_echo_env(tmp_path, monkeypatch):
    monkeypatch.setenv("M8FLOW_BACKEND_DATABASE_URI", f"sqlite:///{tmp_path / 'echo.db'}")
    monkeypatch.setenv("M8FLOW_SQLALCHEMY_ECHO", "true")
    reset_engine()
    try:
        assert get_engine().echo is True
    finally:
        reset_engine()


def test_env_var_mapper_module_is_removed():
    """The host reads M8FLOW_* names directly; nothing copies them to Spiff names."""
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("m8flow_backend.startup.env_var_mapper")


def test_unit_testing_check_reads_only_m8flow_env(monkeypatch):
    from m8flow_backend.config import is_unit_testing_environment

    monkeypatch.delenv("M8FLOW_BACKEND_ENV", raising=False)
    monkeypatch.setenv("SPIFFWORKFLOW_BACKEND_ENV", "unit_testing")
    assert is_unit_testing_environment() is False

    monkeypatch.setenv("M8FLOW_BACKEND_ENV", "unit_testing")
    assert is_unit_testing_environment() is True


def test_overlay_startup_config_module_is_removed():
    """Dead overlay helpers lived in startup/config.py; the rewrite wires the
    two real concerns (templates dir, SQL echo) at their native seams."""
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("m8flow_backend.startup.config")
