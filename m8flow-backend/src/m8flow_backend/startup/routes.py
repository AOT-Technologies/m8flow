# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

import logging
import os

from m8flow_backend.api_versions import DEFAULT_API_VERSION_PREFIX

logger = logging.getLogger(__name__)


def register_root_route(app) -> None:
    """Register the public backend root landing page.

    The view function from root_controller is registered directly (not wrapped)
    so AuthorizationService.get_fully_qualified_api_function_from_request resolves
    it to m8flow_backend.routes.root_controller.root, which is auth-excluded.
    """
    from m8flow_backend.routes.root_controller import root

    rules = [("/", "m8flow_root")]
    # Normalize the WSGI prefix: strip whitespace and trailing slashes so values
    # like "/", "//", or "/api/" cannot produce a duplicate or malformed rule.
    wsgi_path_prefix = (os.environ.get("SPIFFWORKFLOW_BACKEND_WSGI_PATH_PREFIX") or "").strip().rstrip("/")
    if wsgi_path_prefix:
        if not wsgi_path_prefix.startswith("/"):
            wsgi_path_prefix = f"/{wsgi_path_prefix}"
        rules.append((f"{wsgi_path_prefix}/", "m8flow_root_prefixed"))

    existing_rule_paths = {url_rule.rule for url_rule in app.url_map.iter_rules()}
    for rule, endpoint in rules:
        # Idempotency is handled explicitly; any other registration error is a
        # real startup problem and must propagate loudly.
        if endpoint in app.view_functions:
            logger.debug("Root route %s (endpoint %s) already registered; skipping.", rule, endpoint)
            continue
        # Defensive: if the URL path itself is already owned by a different endpoint
        # (e.g. an upstream/base app registered it), do not attempt to add a second
        # rule for the same path — that would raise a hard add_url_rule conflict at
        # startup. Leave the existing route in place and log instead.
        if rule in existing_rule_paths:
            logger.info("Root path %s already registered by another endpoint; leaving it untouched.", rule)
            continue
        app.add_url_rule(rule, endpoint, root, methods=["GET"])

def register_process_model_file_fallback_routes(app) -> None:
    """Route process-model file paths whose {file_name} contains slashes.

    Connexion routes {file_name} as a single URL segment, so multi-segment or
    traversal file names (e.g. ``sub/evil.txt``, ``../evil.json``) never reach
    the controller — Connexion 404s at the router. The old hand-rolled resolver
    mounted file_name as ``<path:file_name>`` so those requests reached the
    controller's ``validate_leaf_file_name`` guard (400 ``invalid_file_name``).
    These plain-Flask fallbacks preserve that contract: Connexion handles the
    single-segment (legitimate) case, and unmatched multi-segment paths fall
    through here to the same controller.
    """
    from m8flow_backend.routes.processes_controller import (
        delete_process_model_file,
        get_process_model_file,
        put_process_model_file,
    )

    base_path = app.config.get("SPIFFWORKFLOW_BACKEND_API_PATH_PREFIX", DEFAULT_API_VERSION_PREFIX)
    rule = f"{base_path}/m8flow/process-models/<modified_process_model_identifier>/files/<path:file_name>"

    def get_view(modified_process_model_identifier: str, file_name: str):
        # Keywords: its @require_permission builds the file-read URI from kwargs.
        return get_process_model_file(
            modified_process_model_identifier=modified_process_model_identifier,
            file_name=file_name,
        )

    def put_view(modified_process_model_identifier: str, file_name: str):
        return put_process_model_file(modified_process_model_identifier, file_name)

    def delete_view(modified_process_model_identifier: str, file_name: str):
        return delete_process_model_file(modified_process_model_identifier, file_name)

    try:
        app.add_url_rule(rule, "m8flow_process_model_get_file_fallback", get_view, methods=["GET"])
        app.add_url_rule(rule, "m8flow_process_model_put_file_fallback", put_view, methods=["PUT"])
        app.add_url_rule(
            rule, "m8flow_process_model_delete_file_fallback", delete_view, methods=["DELETE"]
        )
    except Exception:
        logger.warning("Failed to register process-model file fallback routes – may already exist", exc_info=True)


def register_template_file_fallback_routes(app) -> None:
    from m8flow_backend.routes.templates_controller import template_put_file, template_delete_file

    base_path = app.config.get("SPIFFWORKFLOW_BACKEND_API_PATH_PREFIX", DEFAULT_API_VERSION_PREFIX)
    rule = f"{base_path}/m8flow/templates/<int:id>/files/<path:file_name>"

    def put_view(id: int, file_name: str):
        return template_put_file(id, file_name)

    def delete_view(id: int, file_name: str):
        return template_delete_file(id, file_name)

    try:
        app.add_url_rule(rule, "m8flow_template_put_file", put_view, methods=["PUT"])
        app.add_url_rule(rule, "m8flow_template_delete_file", delete_view, methods=["DELETE"])
    except Exception:
        logger.warning("Failed to register template file fallback routes – may already exist", exc_info=True)
