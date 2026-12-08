# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
# SPDX-License-Identifier: Apache-2.0
"""Single seam for the node-wire import-ordering invariant.

node-wire's entry-point discovery reads NW_ALLOWED_CONNECTORS at import time
and fails closed if it isn't set. Every site that imports node_wire_* must
set the allowlist first, or the allowlist silently stops applying. This
module is the one place that rule lives — app.lifespan and the adapter's
outbound-request connectors all depend on it instead of repeating it.
"""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from typing import Any

_DEFAULT_ALLOWED_CONNECTORS = ",".join(
    (
        "http_generic",
        "m8flow_github",
        "m8flow_n8n",
        "m8flow_smtp",
        "m8flow_slack",
        "m8flow_salesforce",
        "m8flow_stripe",
        "m8flow_postgres",
    )
)


def ensure_allowed_connectors() -> None:
    """Fail-closed node-wire allowlist — HTTP connector only for this host.

    Uses setdefault so an operator-provided NW_ALLOWED_CONNECTORS is never
    overridden.
    """
    os.environ.setdefault("NW_ALLOWED_CONNECTORS", _DEFAULT_ALLOWED_CONNECTORS)


def get_http_generic_connector() -> type[Any]:
    """Return HttpGenericConnector, importing only after the allowlist is set."""
    ensure_allowed_connectors()
    from node_wire_http_generic.logic import HttpGenericConnector

    return HttpGenericConnector


def get_m8flow_connector(connector_id: str) -> type[Any]:
    """Return the BaseConnector subclass for an m8flow connector id.

    Imports only after the allowlist is set, same rule as http_generic. Raises
    ImportError when the wheel is absent, which the caller reports rather than
    letting a 500 escape.
    """
    ensure_allowed_connectors()
    import importlib

    # Fixed module per known connector: nothing caller-supplied ever reaches import.
    loaders = {
        "m8flow_github": lambda: importlib.import_module("node_wire_m8flow_github.logic"),
        "m8flow_n8n": lambda: importlib.import_module("node_wire_m8flow_n8n.logic"),
        "m8flow_smtp": lambda: importlib.import_module("node_wire_m8flow_smtp.logic"),
        "m8flow_slack": lambda: importlib.import_module("node_wire_m8flow_slack.logic"),
        "m8flow_salesforce": lambda: importlib.import_module("node_wire_m8flow_salesforce.logic"),
        "m8flow_stripe": lambda: importlib.import_module("node_wire_m8flow_stripe.logic"),
        "m8flow_postgres": lambda: importlib.import_module("node_wire_m8flow_postgres.logic"),
    }
    allowed = {c.strip() for c in os.environ["NW_ALLOWED_CONNECTORS"].split(",") if c.strip()}
    if connector_id not in allowed or connector_id not in loaders:
        raise ImportError(f"connector '{connector_id}' is not an allowed m8flow connector")
    module = loaders[connector_id]()
    for attribute in vars(module).values():
        if (
            isinstance(attribute, type)
            and getattr(attribute, "connector_id", None) == connector_id
        ):
            return attribute
    raise ImportError(f"no connector class with connector_id '{connector_id}'")


def get_ssrf_gate() -> tuple[Callable[[str], Awaitable[None]], type[Exception]] | None:
    """Return (assert_safe_destination, SsrfBlockedError), or None if unavailable.

    http_generic's SSRF gate is a private symbol. Callers must treat a None
    result as "refuse the request" — never as "skip the check".
    """
    ensure_allowed_connectors()
    try:
        from node_wire_http_generic.logic import SsrfBlockedError, _assert_safe_destination
    except ImportError:
        return None
    return _assert_safe_destination, SsrfBlockedError
