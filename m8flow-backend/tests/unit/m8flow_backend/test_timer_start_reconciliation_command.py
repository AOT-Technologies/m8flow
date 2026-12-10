# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace

from flask import Flask, g


_SCRIPT = (
    Path(__file__).resolve().parents[3] / "bin" / "reconcile_published_timer_starts.py"
)


def _command_module():
    spec = importlib.util.spec_from_file_location(
        "timer_start_reconciliation_command", _SCRIPT
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_system_backfill_command_uses_wrapped_flask_app_context(monkeypatch):
    command = _command_module()
    flask_app = Flask("timer-start-reconciliation-command-test")
    connexion_app = SimpleNamespace(app=flask_app)
    app_module = ModuleType("m8flow_backend.app")
    app_module.app = connexion_app
    session = SimpleNamespace(close=lambda: None)
    result = SimpleNamespace(candidates=[], reconciled=[], failures={})
    calls = []

    monkeypatch.setitem(sys.modules, "m8flow_backend.app", app_module)
    db_module = ModuleType("m8flow_backend.db")
    db_module.get_session_factory = lambda: lambda: session
    monkeypatch.setitem(sys.modules, "m8flow_backend.db", db_module)
    services_package = ModuleType("m8flow_backend.services")
    services_package.__path__ = []
    monkeypatch.setitem(sys.modules, "m8flow_backend.services", services_package)
    reconciliation_module = ModuleType(
        "m8flow_backend.services.timer_start_reconciliation"
    )

    def backfill(received_session):
        calls.append((received_session, g.db_session, g.m8flow_owns_db_session))
        return result

    reconciliation_module.backfill_active_tenants_timer_start_models = backfill
    reconciliation_module.reconcile_published_timer_start_models = (
        lambda **_kwargs: result
    )
    monkeypatch.setitem(
        sys.modules,
        "m8flow_backend.services.timer_start_reconciliation",
        reconciliation_module,
    )

    assert command.main(["--all-tenants", "--apply", "--system-backfill"]) == 0
    assert calls == [(session, session, False)]
