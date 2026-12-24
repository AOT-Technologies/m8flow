# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

from types import SimpleNamespace

import pytest

import m8flow_backend.authorization as authorization
from m8flow_backend.api_versions import API_VERSION_PREFIXES


@pytest.fixture
def regular_user(monkeypatch):
    user = SimpleNamespace(groups=[], principal=None)
    monkeypatch.setattr(authorization, "actor_is_super_admin", lambda _user: False)
    return user


@pytest.mark.parametrize("path", ["/onboarding", "/v1.0/onboarding"])
def test_allow_uri_normalizes_standard_granted_route(path, regular_user, monkeypatch):
    seen = []

    def resource_permitted(_session, _user, _action, _resource_type, resource_id, **_kwargs):
        seen.append(resource_id)
        return resource_id == "/onboarding"

    monkeypatch.setattr(authorization, "_resource_permitted", resource_permitted)

    assert authorization.allow_uri(regular_user, "GET", path, session=object()) is True
    assert seen == ["/onboarding"]


@pytest.mark.parametrize("allowed", [True, False])
@pytest.mark.parametrize("method,canonical,action,target", [
    ("POST", "/process-instances/123/suspend", "execute", "/process-instances/123"),
    ("POST", "/tasks/123/complete", "create", "/tasks/123/complete"),
    ("GET", "/tasks", "read", "/tasks"),
])
def test_repeated_slashes_preserve_non_message_authorization(
    method, canonical, action, target, allowed, regular_user, monkeypatch,
):
    seen = []

    def permitted(_session, _user, actual_action, resource_type, resource_id, **_kwargs):
        seen.append((actual_action, resource_type, resource_id))
        return allowed

    monkeypatch.setattr(authorization, "_resource_permitted", permitted)
    for path in (canonical, "/v1.0" + canonical, "//v1.0" + canonical.replace("/", "//") + "//"):
        assert authorization.allow_uri(
            regular_user, method, path, session=object(), group_fallback=False,
        ) is allowed
    assert seen == [(action, "tenant", target)] * 3


@pytest.mark.parametrize("path", [
    "/m8flow/messages/correlate",
    "/m8flow/messages/correlate/",
    "/v1.0/m8flow/messages/correlate",
    "/v1.0/m8flow/messages/correlate/",
    "//v1.0//m8flow//messages//correlate",
    "//m8flow//messages//correlate//",
])
@pytest.mark.parametrize("allowed", [True, False])
def test_message_correlation_post_requires_execute(path, allowed, regular_user, monkeypatch):
    seen = []

    def resource_permitted(_session, _user, action, resource_type, resource_id, **_kwargs):
        seen.append((action, resource_type, resource_id))
        return allowed

    monkeypatch.setattr(authorization, "_resource_permitted", resource_permitted)
    assert authorization.allow_uri(regular_user, "POST", path, session=object()) is allowed
    assert seen == [("execute", "tenant", "/m8flow/messages/correlate")]


@pytest.mark.parametrize("path", [
    "/v1.0/m8flow/messages/correlate-other/",
    "/v1.0/m8flow/messages/correlate/other",
])
def test_message_correlation_remap_does_not_match_other_routes(path, regular_user, monkeypatch):
    seen = []
    monkeypatch.setattr(
        authorization, "_resource_permitted",
        lambda _session, _user, action, _resource_type, resource_id: seen.append((action, resource_id)) or False,
    )
    assert authorization.allow_uri(regular_user, "POST", path, session=object(), group_fallback=False) is False
    assert seen == [("create", path.removeprefix("/v1.0").rstrip("/"))]


@pytest.mark.parametrize(
    ("method", "suffix", "expected_action", "expected_target"),
    [
        ("GET", "finance:invoice-approval/versions/", "read", "/process-model-files/finance/invoice-approval"),
        ("GET", "finance%3Ainvoice-approval/versions", "read", "/process-model-files/finance/invoice-approval"),
        ("GET", "finance%2Finvoice-approval/versions", "read", "/process-model-files/finance/invoice-approval"),
        ("GET", "finance%253Ainvoice-approval/versions", "read", "/process-model-files/finance/invoice-approval"),
        ("POST", "finance%3Ainvoice-approval/publish", "update", "/process-models"),
        ("PUT", "finance%2Finvoice-approval/working-version", "update", "/process-models"),
        ("POST", "finance:invoice-approval/start", "create", "/process-instances"),
        ("GET", "finance:invoice-approval/unknown", "read", None),
        ("POST", "finance:invoice-approval/unknown/publish", "create", None),
        ("POST", "%2F/publish", "create", None),
        ("POST", "finance%253A%252e%252e%253Ainvoice-approval/publish", "create", None),
        ("POST", "finance%2525253Ainvoice-approval/publish", "create", None),
        ("GET", "versions", "read", None),
    ],
)
def test_allow_uri_maps_only_valid_process_model_version_routes(
    method, suffix, expected_action, expected_target, regular_user, monkeypatch,
):
    path = f"/m8flow/process-models/{suffix}"
    seen = []

    def resource_permitted(_session, _user, action, _resource_type, resource_id, **_kwargs):
        seen.append((action, resource_id))
        return resource_id == expected_target

    monkeypatch.setattr(authorization, "_resource_permitted", resource_permitted)
    assert authorization.allow_uri(regular_user, method, f"/v1.0{path}", session=object()) is (expected_target is not None)
    assert seen == [(expected_action, expected_target or path)]


@pytest.mark.parametrize(
    "path", ["/secrets", "/secrets/", "/v1.0/secrets", "/v1.0/secrets/"]
)
def test_allow_uri_normalizes_no_group_fallback_route(path, regular_user, monkeypatch):
    fallback_calls = []
    monkeypatch.setattr(authorization, "_resource_permitted", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(
        authorization,
        "_group_identifier_fallback",
        lambda _user, candidate: fallback_calls.append(candidate) or True,
    )

    assert authorization.allow_uri(regular_user, "GET", path, session=object()) is False
    assert fallback_calls == []


@pytest.mark.parametrize("path", ["/m8flow/home-task-count", "/v1.0/m8flow/home-task-count"])
@pytest.mark.parametrize("has_explicit_grant", [False, True])
def test_allow_uri_normalizes_home_task_count_and_requires_explicit_grant(
    path, has_explicit_grant, monkeypatch
):
    user = SimpleNamespace(groups=[], principal=None)
    # Even super-admins do not get the implicit global shortcut for a personal
    # task queue, but a materialized target grant remains honored.
    monkeypatch.setattr(authorization, "actor_is_super_admin", lambda _user: True)
    seen = []

    def resource_permitted(_session, _user, _action, _resource_type, resource_id, **_kwargs):
        seen.append(resource_id)
        return has_explicit_grant

    monkeypatch.setattr(authorization, "_resource_permitted", resource_permitted)

    assert authorization.allow_uri(user, "GET", path, session=object()) is has_explicit_grant
    assert seen == ["/m8flow/home-task-count"]


def test_home_task_count_permission_fails_closed_and_logs_without_flask_context(caplog):
    user = SimpleNamespace(groups=[], principal=None)

    assert authorization.allow_uri(user, "GET", "/m8flow/home-task-count") is False
    assert "no database session is available" in caplog.text


def test_home_task_count_permission_fails_closed_without_request_session(app):
    user = SimpleNamespace(groups=[], principal=None)

    with app.test_request_context("/v1.0/permissions-check"):
        assert authorization.allow_uri(user, "GET", "/m8flow/home-task-count") is False


@pytest.mark.parametrize(
    "path",
    [
        "/m8flow/task-review/{id}/submit",
        "/m8flow/task-review-access/{id}/submit",
        "/m8flow/task-review/123/submit/",
        "/v1.0/m8flow/task-review/{id}/submit/",
        "/v1.0/m8flow/task-review-access/123/submit/",
    ],
)
def test_super_admin_cannot_submit_task_review_for_all_uri_shapes(path, monkeypatch):
    user = SimpleNamespace(groups=[], principal=None)
    monkeypatch.setattr(authorization, "actor_is_super_admin", lambda _user: True)

    assert authorization.allow_uri(user, "POST", path, session=object()) is False


@pytest.mark.parametrize(
    ("path", "expected_target"),
    [
        (
            "/m8flow/task-review/{id}/submit",
            "/m8flow/task-review-access/{id}/submit",
        ),
        (
            "/m8flow/task-review-access/{id}/submit/",
            "/m8flow/task-review-access/{id}/submit",
        ),
        (
            "/v1.0/m8flow/task-review/123/submit/",
            "/m8flow/task-review-access/123/submit",
        ),
        (
            "/v1.0/m8flow/task-review-access/123/submit",
            "/m8flow/task-review-access/123/submit",
        ),
    ],
)
def test_task_review_submit_shapes_use_canonical_target_and_no_group_fallback(
    path, expected_target, regular_user, monkeypatch
):
    targets = []
    fallback_calls = []
    monkeypatch.setattr(
        authorization,
        "_resource_permitted",
        lambda _session, _user, _action, _resource_type, resource_id, **_kwargs: (
            targets.append(resource_id) or False
        ),
    )
    monkeypatch.setattr(
        authorization,
        "_group_identifier_fallback",
        lambda _user, candidate: fallback_calls.append(candidate) or True,
    )

    assert authorization.allow_uri(regular_user, "POST", path, session=object()) is False
    assert targets == [expected_target]
    assert fallback_calls == []


@pytest.mark.parametrize(
    ("path", "expected_instance"),
    [
        ("/process-instances/{id}/suspend", "/process-instances/{id}"),
        ("/process-instances/{id}/resume", "/process-instances/{id}"),
        ("/process-instances/{id}/terminate", "/process-instances/{id}"),
        ("/process-instances/42/suspend", "/process-instances/42"),
        ("/process-instances/42/resume", "/process-instances/42"),
        ("/process-instances/42/terminate", "/process-instances/42"),
        ("/process-instances/42/terminate/", "/process-instances/42"),
    ],
)
def test_lifecycle_route_regex_matches_canonical_paths(path, expected_instance):
    match = authorization._LIFECYCLE_ROUTE.fullmatch(path)
    assert match is not None
    assert match.group(1) == expected_instance


@pytest.mark.parametrize(
    "path",
    [
        "/process-instances",
        "/process-instances/",
        "/process-instances/42",
        "/process-instances/for-me",
        "/process-instances/42/events",
        "/process-instances/42/unknown",
        "/process-instances/42/task-runs/not-a-run/retry",
        "/process-instances/42/task-runs/5cb0e5b1-64f6-4219-9e3d-5e1d57eeb6ca/retry-availability",
        "/process-instances/42/task-runs/not-a-run/retry/extra",
        "/process-instances/42/suspend/extra",
        "/v3.0/process-instances/42/suspend",
    ],
)
def test_lifecycle_route_regex_does_not_match_other_instance_routes(path):
    assert authorization._LIFECYCLE_ROUTE.fullmatch(path) is None


@pytest.mark.parametrize(
    "path",
    [
        "/v3.0/process-instances/42/suspend",
        "/v3.0/tasks/42/complete",
        "/v2.0foo/process-instances/42/suspend",
    ],
)
def test_unsupported_version_prefix_does_not_normalize_to_a_granted_resource(
    path, regular_user, monkeypatch
):
    seen = []
    canonical_resource = "/process-instances/42"

    def resource_permitted(_session, _user, _action, _resource_type, resource_id, **_kwargs):
        seen.append(resource_id)
        # Model a grant that would allow a canonical lifecycle resource if the
        # unsupported prefix were incorrectly stripped.
        return resource_id == canonical_resource

    monkeypatch.setattr(authorization, "_resource_permitted", resource_permitted)

    assert authorization._normalize_authorization_path(path) == path
    assert authorization.allow_uri(regular_user, "POST", path, session=object()) is False
    assert seen == [path]


@pytest.mark.parametrize("version_prefix", API_VERSION_PREFIXES)
@pytest.mark.parametrize(
    ("suffix", "expected_instance"),
    [
        ("/process-instances/{id}/suspend", "/process-instances/{id}"),
        ("/process-instances/42/retry", "/process-instances/42"),
    ],
)
def test_supported_versioned_lifecycle_routes_normalize_before_matching(
    version_prefix, suffix, expected_instance
):
    normalized = authorization._normalize_authorization_path(f"{version_prefix}{suffix}")
    match = authorization._LIFECYCLE_ROUTE.fullmatch(normalized)

    assert match is not None
    assert match.group(1) == expected_instance


@pytest.mark.parametrize(
    ("path", "expected_target"),
    [
        ("/process-instances/{id}/suspend", "/process-instances/{id}"),
        ("/process-instances/{id}/resume", "/process-instances/{id}"),
        ("/process-instances/{id}/terminate", "/process-instances/{id}"),
        ("/process-instances/42/suspend", "/process-instances/42"),
        ("/process-instances/42/resume", "/process-instances/42"),
        ("/process-instances/42/terminate", "/process-instances/42"),
        ("/process-instances/42/terminate/", "/process-instances/42"),
        ("/v2.0/process-instances/{id}/suspend", "/process-instances/{id}"),
        ("/v2.0/process-instances/{id}/resume", "/process-instances/{id}"),
        ("/v2.0/process-instances/{id}/terminate", "/process-instances/{id}"),
        ("/v2.0/process-instances/42/suspend", "/process-instances/42"),
        ("/v2.0/process-instances/42/resume", "/process-instances/42"),
        ("/v2.0/process-instances/42/terminate", "/process-instances/42"),
        ("/v2.0/process-instances/42/terminate/", "/process-instances/42"),
    ],
)
def test_allow_uri_remaps_lifecycle_post_to_execute_for_versioned_and_unversioned(
    path, expected_target, regular_user, monkeypatch
):
    seen = []

    def resource_permitted(_session, _user, action, _resource_type, resource_id, **_kwargs):
        seen.append((action, resource_id))
        return True

    monkeypatch.setattr(authorization, "_resource_permitted", resource_permitted)

    assert authorization.allow_uri(regular_user, "POST", path, session=object()) is True
    assert seen == [("execute", expected_target)]


@pytest.mark.parametrize("version_prefix", API_VERSION_PREFIXES)
@pytest.mark.parametrize(
    ("route", "action"),
    [
        ("/process-instances/{id}/task-runs/{task_run_id}/retry", "POST"),
        ("/process-instances/{id}/task-runs/{task_run_id}/retry-availability", "execute"),
    ],
)
def test_task_retry_routes_use_only_the_dedicated_grant(
    version_prefix, route, action, regular_user, monkeypatch
):
    seen = []
    monkeypatch.setattr(
        authorization, "_has_task_retry_grant",
        lambda _session, _user: seen.append("task.retry") or True,
    )

    assert authorization.allow_uri(
        regular_user,
        action,
        f"{version_prefix}{route.format(id='42', task_run_id='run-1')}",
        session=object(),
    ) is True
    assert seen == ["task.retry"]


def test_task_retry_route_does_not_fall_back_to_process_instance_execute_grant(
    regular_user, monkeypatch
):
    seen = []
    monkeypatch.setattr(
        authorization, "_has_task_retry_grant",
        lambda _session, _user: seen.append("task.retry") or False,
    )
    monkeypatch.setattr(
        authorization, "_resource_permitted",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("generic grant checked")),
    )

    assert authorization.allow_uri(
        regular_user,
        "POST",
        "/v2.0/process-instances/42/task-runs/run-1/retry",
        session=object(),
    ) is False
    assert seen == ["task.retry"]


def test_task_retry_grant_ignores_legacy_broad_task_retry_target(regular_user, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(
        authorization,
        "_user_grants",
        lambda _session, _user: (
            SimpleNamespace(
                command="task.retry",
                resource_type="tenant",
                resource_id="/process-instances/%",
                permission="execute",
                grant_type="permit",
            ),
        ),
    )

    assert authorization._has_task_retry_grant(object(), regular_user) is False


@pytest.mark.parametrize(
    "path",
    ["/process-instances", "/v1.0/process-instances", "/process-instances/", "/v1.0/process-instances/"],
)
def test_allow_uri_does_not_remap_start_process_instance(path, regular_user, monkeypatch):
    seen = []

    def resource_permitted(_session, _user, action, _resource_type, resource_id, **_kwargs):
        seen.append((action, resource_id))
        return True

    monkeypatch.setattr(authorization, "_resource_permitted", resource_permitted)

    assert authorization.allow_uri(regular_user, "POST", path, session=object()) is True
    assert seen == [("create", "/process-instances")]



def _user_with_groups(*identifiers):
    return SimpleNamespace(
        id=7, groups=[SimpleNamespace(identifier=item) for item in identifiers], principal=None
    )


@pytest.mark.parametrize(
    "path", ["/process-instances", "/v1.0/process-instances", "/v1.0/process-instances/", "process-instances//"]
)
def test_editor_group_fallback_does_not_imply_tenant_wide_instance_read(path, monkeypatch):
    """editors read only instances they started, so their role-name
    fallback must not stand in for the tenant-wide instance grant."""
    monkeypatch.setattr(authorization, "current_tenant_identifiers", lambda: ())
    editor = _user_with_groups("t1:editor")

    # Any spelling of a read (HTTP verb, any case, or no action at all) stays suppressed.
    for action in ("read", "READ", "GET", "get", "Head", None):
        assert authorization._group_identifier_fallback(editor, path, action) is False, action
    assert authorization._group_identifier_fallback(_user_with_groups("t1:tenant-admin"), path, "read") is True
    # Starting an instance (create) and own-instance read are unaffected.
    assert authorization._group_identifier_fallback(editor, path, "create") is True
    assert authorization._group_identifier_fallback(editor, path, "POST") is True
    assert authorization._group_identifier_fallback(editor, "/v1.0/process-instances/for-me", "read") is True


def test_editor_without_tenant_wide_grant_is_scoped_to_own_instances(monkeypatch):
    monkeypatch.setattr(authorization, "actor_is_super_admin", lambda _user: False)
    monkeypatch.setattr(authorization, "current_tenant_identifiers", lambda: ())
    monkeypatch.setattr(authorization, "_resource_permitted", lambda *_args, **_kwargs: False)

    assert authorization.instance_initiator_scope(_user_with_groups("t1:editor"), session=object()) == 7
    assert authorization.instance_initiator_scope(_user_with_groups("t1:tenant-admin"), session=object()) is None
