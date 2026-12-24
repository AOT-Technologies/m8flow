# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""YAML grant boundary for tenant-admin members/groups/roles.

`_uri_permitted` is the seam (same as test_v1_permission_gaps): it reads DB
rows from m8flow.yml and never consults `_group_identifier_fallback`, which
would otherwise let tenant-admin (and editor) through on every path.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from m8flow_core.services.authorization import (
    build_authorization_request,
    find_or_create_principal_for_group,
)
from m8flow_core.models.permission_assignment import PermissionAssignmentModel
from m8flow_core.models.permission_target import PermissionTargetModel
from m8flow_core.models.principal import PrincipalModel

from m8flow_backend import identity
from m8flow_backend.authorization import HostAuthorizationPolicy, _path_matches, _resource_permitted
from m8flow_backend.identity import ensure_membership, ensure_tenant, ensure_user, sync_groups

_TENANT_ID = "t1"
_SERVICE = "https://example.test/realms/m8flow"

_MEMBER_PATHS = (
    f"/m8flow/tenants/{_TENANT_ID}/members",
    f"/m8flow/tenants/{_TENANT_ID}/members/alice",
    f"/m8flow/tenants/{_TENANT_ID}/members/alice/roles/submitter",
    f"/m8flow/tenants/{_TENANT_ID}/available-users",
    f"/m8flow/tenants/{_TENANT_ID}/groups",
    f"/m8flow/tenants/{_TENANT_ID}/groups/Designers",
    f"/m8flow/tenants/{_TENANT_ID}/groups/Designers/members/alice",
    f"/m8flow/tenants/{_TENANT_ID}/groups/Designers/roles/submitter",
)

_INVITATION_PATHS = (
    f"/m8flow/tenants/{_TENANT_ID}/invitations",
    f"/m8flow/tenants/{_TENANT_ID}/invitations/inv-1",
    f"/m8flow/tenants/{_TENANT_ID}/invitations/inv-1/resend",
)


def _resource_path_permitted(session, user, action: str, path: str) -> bool:
    """Exercise the canonical resource-pair authorization seam.

    The YAML grants still use route-shaped resource IDs for this legacy host
    surface, but authorization itself must go through explicit resource
    fields rather than a URI-target API.
    """
    return _resource_permitted(session, user, action, "tenant", path)


def _provision_tenant_role(db_session, *, username: str, group_name: str):
    tenant = ensure_tenant(db_session, tenant_id=_TENANT_ID, slug=_TENANT_ID)
    user = ensure_user(db_session, username=username, service=_SERVICE, service_id=username)
    ensure_membership(db_session, user, tenant)
    sync_groups(db_session, user=user, group_identifiers=[f"{_TENANT_ID}:{group_name}"], tenant_id=_TENANT_ID)
    identity.import_yaml(db_session, tenant_id=_TENANT_ID)
    db_session.commit()
    db_session.expire_all()
    db_session.refresh(user)
    return user


def _grant_resource_permission(
    db_session,
    *,
    user,
    group_name: str,
    command: str,
    resource_type: str,
    resource_id: str,
    permission: str,
):
    group = next(group for group in user.groups if group.identifier == f"{_TENANT_ID}:{group_name}")
    principal = find_or_create_principal_for_group(db_session, group_id=group.id)
    target = PermissionTargetModel(
        command=command,
        resource_type=resource_type,
        resource_id=resource_id,
    )
    db_session.add(target)
    db_session.flush()
    db_session.add(
        PermissionAssignmentModel(
            principal_id=principal.id,
            permission_target_id=target.id,
            permission=permission,
            grant_type="permit",
        )
    )
    db_session.commit()


def test_tenant_admin_yaml_grants_members_groups_and_roles(db_session):
    user = _provision_tenant_role(db_session, username="tadmin-yaml", group_name="tenant-admin")
    for path in _MEMBER_PATHS:
        for action in ("read", "create", "update", "delete"):
            if path.endswith("/available-users") and action != "read":
                continue
            assert _resource_path_permitted(db_session, user, action, path) is True, (action, path)


def test_tenant_admin_yaml_does_not_grant_invitation_management(db_session):
    """Invitation HTTP stays super-admin-only. Do not add read/create/delete
    YAML rows for invitations. `update /m8flow/tenants/*` (rename) already
    prefix-matches invitation paths; there is no PUT invitation route."""
    user = _provision_tenant_role(db_session, username="tadmin-invites", group_name="tenant-admin")
    for path in _INVITATION_PATHS:
        for action in ("read", "create", "delete"):
            assert _resource_path_permitted(db_session, user, action, path) is False, (action, path)


def test_editor_yaml_does_not_grant_members_or_groups(db_session):
    user = _provision_tenant_role(db_session, username="editor-yaml-members", group_name="editor")
    for path in _MEMBER_PATHS:
        assert _resource_path_permitted(db_session, user, "read", path) is False, path
        assert _resource_path_permitted(db_session, user, "create", path) is False, path


def test_tenant_admin_yaml_does_not_grant_tenant_registry_reads(db_session):
    """read on members/groups must not open super-admin registry GET by id."""
    user = _provision_tenant_role(db_session, username="tadmin-registry", group_name="tenant-admin")
    for path in ("/m8flow/tenants", f"/m8flow/tenants/{_TENANT_ID}", f"/m8flow/tenants/slug/{_TENANT_ID}"):
        assert _resource_path_permitted(db_session, user, "read", path) is False, path


def test_tenant_admin_can_start_concrete_process_model_from_tenant_grant(db_session):
    """The host's tenant-wide start grant must satisfy core's model target."""
    user = _provision_tenant_role(db_session, username="tadmin-start", group_name="tenant-admin")
    request = build_authorization_request(
        tenant_id=_TENANT_ID,
        actor_user_id=user.id,
        command_key="process.start",
        resource_id="Test/single-approval15",
    )

    decision = HostAuthorizationPolicy().authorize(db_session, request)

    assert decision.allowed is True


def test_process_start_accepts_legacy_commandless_tenant_route_grant(db_session):
    """Old commandless start rows remain usable while tenants are reseeded."""
    from types import SimpleNamespace

    class _Result:
        def __init__(self, rows):
            self.rows = rows

        def all(self):
            return self.rows

        def unique(self):
            return self

    class _Session:
        def __init__(self):
            self.calls = 0

        def scalars(self, _query):
            self.calls += 1
            if self.calls == 1:
                return _Result([SimpleNamespace(id=7)])
            return _Result(
                [
                    SimpleNamespace(
                        permission="start",
                        grant_type="permit",
                        permission_target=SimpleNamespace(
                            resource_type="tenant",
                            resource_id="/process-models/%",
                            command=None,
                        ),
                    )
                ]
            )

    user = SimpleNamespace(
        principal=None,
        groups=[SimpleNamespace(id=1)],
    )

    assert _resource_permitted(
        _Session(),
        user,
        "start",
        "tenant",
        "/process-models/legacy-start",
        command="process.start",
        allow_legacy_commandless=True,
    ) is True


def test_seeded_yaml_allows_process_definition_import_and_process_start(db_session):
    """Typed import and start requests work against seeded YAML targets."""
    user = _provision_tenant_role(db_session, username="editor-seeded-commands", group_name="editor")
    policy = HostAuthorizationPolicy()

    import_request = build_authorization_request(
        tenant_id=_TENANT_ID,
        actor_user_id=user.id,
        command_key="process_definition.import",
        resource_id="Test/imported-model",
    )
    start_request = build_authorization_request(
        tenant_id=_TENANT_ID,
        actor_user_id=user.id,
        command_key="process.start",
        resource_id="Test/imported-model",
    )

    assert import_request.resource_type == "process_definition"
    assert policy.authorize(db_session, import_request).allowed is True
    assert start_request.resource_type == "process_model"
    assert policy.authorize(db_session, start_request).allowed is True


@pytest.mark.parametrize("wildcard", ["%", "*"])
def test_resource_permitted_accepts_percent_and_yaml_wildcards_for_process_definitions(
    db_session, wildcard
):
    """Both persisted wildcard representations authorize the same path.

    ``%`` is the canonical representation used by the core database model;
    ``*`` is the representation used in YAML and may remain in rows created
    by an older importer. Neither representation should change the grant
    result for a concrete process definition path.
    """
    user = _provision_tenant_role(
        db_session,
        username=f"wildcard-{wildcard.replace('%', 'percent')}",
        group_name="editor",
    )
    _grant_resource_permission(
        db_session,
        user=user,
        group_name="editor",
        command=f"process-definition-wildcard-{wildcard}",
        resource_type="tenant",
        resource_id=f"/process-definitions/{wildcard}",
        permission="read",
    )

    assert (
        _resource_permitted(
            db_session,
            user,
            "read",
            "tenant",
            "/process-definitions/foo",
        )
        is True
    )


def test_path_matching_requires_explicit_wildcard_for_descendants():
    assert _path_matches("/foo/bar", "/foo/bar") is True
    assert _path_matches("/foo/bar/baz", "/foo/bar") is False
    assert _path_matches("/foo/bar/baz", "/foo/bar/*") is True
    assert _path_matches("/foo/bar/baz", "/foo/bar/%") is True


def test_legacy_tenant_route_targets_preserve_prefix_compatibility(db_session):
    user = _provision_tenant_role(db_session, username="legacy-prefix", group_name="editor")
    _grant_resource_permission(
        db_session,
        user=user,
        group_name="editor",
        command="legacy-route-prefix",
        resource_type="tenant",
        resource_id="/legacy-route",
        permission="read",
    )

    assert _resource_permitted(
        db_session,
        user,
        "read",
        "tenant",
        "/legacy-route/nested",
        command="legacy-route-prefix",
    ) is True
    assert _resource_permitted(
        db_session,
        user,
        "read",
        "tenant",
        "/legacy-route-sibling",
        command="legacy-route-prefix",
    ) is False


def test_legacy_null_resource_type_with_resource_id_is_skipped(db_session, caplog):
    """Ambiguous null-type rows do not become tenant wildcard grants."""
    user = _provision_tenant_role(db_session, username="legacy-target", group_name="editor")
    group = next(group for group in user.groups if group.identifier == f"{_TENANT_ID}:editor")
    principal = db_session.scalars(
        select(PrincipalModel).where(PrincipalModel.group_id == group.id)
    ).one()
    target = PermissionTargetModel(
        command="legacy-route-read",
        resource_type="tenant",
        resource_id="/legacy-resource/%",
    )
    db_session.add(target)
    db_session.flush()
    db_session.add(
        PermissionAssignmentModel(
            principal_id=principal.id,
            permission_target_id=target.id,
            permission="read",
            grant_type="permit",
        )
    )
    db_session.commit()
    # Core 0.2.1 rejects this state at the ORM/database boundary. Emulate a
    # row from before typed targets were introduced without weakening the
    # current schema constraints.
    target.__dict__["resource_type"] = None

    assert _resource_path_permitted(db_session, user, "read", "/legacy-resource/42") is False
    assert _resource_permitted(
        db_session,
        user,
        "read",
        "process_definition",
        "/legacy-resource/42",
    ) is False
    assert "Skipping ambiguous permission target" in caplog.text


def test_legacy_tenant_uri_fallback_handles_null_resource_id(db_session):
    """A partially migrated tenant target can still authorize from its URI."""
    user = _provision_tenant_role(db_session, username="legacy-null-resource-id", group_name="editor")
    group = next(group for group in user.groups if group.identifier == f"{_TENANT_ID}:editor")
    principal = db_session.scalars(
        select(PrincipalModel).where(PrincipalModel.group_id == group.id)
    ).one()
    target = PermissionTargetModel(
        command="legacy-null-resource-id",
        resource_type="tenant",
        resource_id=None,
    )
    db_session.add(target)
    db_session.flush()
    db_session.add(
        PermissionAssignmentModel(
            principal_id=principal.id,
            permission_target_id=target.id,
            permission="read",
            grant_type="permit",
        )
    )
    db_session.commit()
    # Emulate a legacy ORM row whose URI survived while resource_id was not
    # populated by the typed-target migration.
    target.__dict__["resource_type"] = None
    target.__dict__["uri"] = "/legacy-resource/%"

    assert _resource_path_permitted(db_session, user, "read", "/legacy-resource/42") is True
    assert _resource_permitted(
        db_session,
        user,
        "read",
        "process_definition",
        "/legacy-resource/42",
    ) is False


def test_unknown_resource_type_does_not_fall_back_to_tenant(db_session):
    """Malformed typed targets must fail closed rather than regain URI access."""
    user = _provision_tenant_role(db_session, username="unknown-target", group_name="editor")
    group = next(group for group in user.groups if group.identifier == f"{_TENANT_ID}:editor")
    principal = db_session.scalars(
        select(PrincipalModel).where(PrincipalModel.group_id == group.id)
    ).one()
    target = PermissionTargetModel(
        command="unknown-resource-type",
        resource_type="tenant",
        resource_id="/unknown-resource/%",
    )
    db_session.add(target)
    db_session.flush()
    db_session.add(
        PermissionAssignmentModel(
            principal_id=principal.id,
            permission_target_id=target.id,
            permission="read",
            grant_type="permit",
        )
    )
    db_session.commit()
    target.__dict__["resource_type"] = "legacy-uri"

    assert _resource_path_permitted(db_session, user, "read", "/unknown-resource/42") is False


def test_submitter_can_claim_concrete_task_from_tenant_grant(db_session):
    """Task work uses the same tenant-scoped host grant as task review routes."""
    user = _provision_tenant_role(db_session, username="submitter-claim", group_name="submitter")
    for command_key in ("task.claim", "task.complete"):
        request = build_authorization_request(
            tenant_id=_TENANT_ID,
            actor_user_id=user.id,
            command_key=command_key,
            resource_id=55,
        )

        assert request.permission == "execute"
        decision = HostAuthorizationPolicy().authorize(db_session, request)

        assert decision.allowed is True


def test_process_lifecycle_uses_execute_and_not_create(db_session):
    """Creating process instances must not grant lifecycle control."""
    editor = _provision_tenant_role(db_session, username="editor-lifecycle-policy", group_name="editor")
    tenant_admin = _provision_tenant_role(
        db_session, username="tenant-admin-lifecycle-policy", group_name="tenant-admin"
    )
    submitter = _provision_tenant_role(
        db_session, username="submitter-lifecycle-policy", group_name="submitter"
    )

    for command_key in (
        "process.suspend",
        "process.resume",
        "process.retry",
        "process.terminate",
    ):
        editor_request = build_authorization_request(
            tenant_id=_TENANT_ID,
            actor_user_id=editor.id,
            command_key=command_key,
            resource_id=42,
        )
        submitter_request = build_authorization_request(
            tenant_id=_TENANT_ID,
            actor_user_id=submitter.id,
            command_key=command_key,
            resource_id=42,
        )

        tenant_admin_request = build_authorization_request(
            tenant_id=_TENANT_ID,
            actor_user_id=tenant_admin.id,
            command_key=command_key,
            resource_id=42,
        )
        assert HostAuthorizationPolicy().authorize(db_session, submitter_request).allowed is False
        assert editor_request.permission == "execute"
        assert HostAuthorizationPolicy().authorize(db_session, editor_request).allowed is True
        assert HostAuthorizationPolicy().authorize(db_session, tenant_admin_request).allowed is True

    # The submitter still has the unrelated process-instance create grant.
    assert _resource_path_permitted(db_session, submitter, "create", "/process-instances/42") is True


def test_lifecycle_commands_use_direct_process_instance_resource_grants(db_session):
    """Core-style process_instance/id grants authorize every lifecycle command."""
    user = _provision_tenant_role(db_session, username="direct-lifecycle", group_name="direct-lifecycle")
    policy = HostAuthorizationPolicy()
    commands = ("process.suspend", "process.resume", "process.retry", "process.terminate")

    for command in commands:
        _grant_resource_permission(
            db_session,
            user=user,
            group_name="direct-lifecycle",
            command=command,
            resource_type="process_instance",
            resource_id="42",
            permission="execute",
        )
        request = build_authorization_request(
            tenant_id=_TENANT_ID,
            actor_user_id=user.id,
            command_key=command,
            resource_id=42,
        )

        assert request.resource_type == "process_instance"
        assert request.permission == "execute"
        assert policy.authorize(db_session, request).allowed is True


def test_task_retry_requires_dedicated_task_run_grant(db_session, monkeypatch):
    """A generic process-instance task.retry target cannot authorize retries."""
    user = _provision_tenant_role(db_session, username="direct-task-retry", group_name="direct-task-retry")
    _grant_resource_permission(
        db_session,
        user=user,
        group_name="direct-task-retry",
        command="task.retry",
        resource_type="process_instance",
        resource_id="42",
        permission="execute",
    )
    request = build_authorization_request(
        tenant_id=_TENANT_ID,
        actor_user_id=user.id,
        command_key="task.retry",
        resource_id=42,
    )

    monkeypatch.setattr("m8flow_backend.authorization.current_tenant_id_or_none", lambda: _TENANT_ID)
    assert HostAuthorizationPolicy().authorize(db_session, request).allowed is False


def test_lifecycle_commands_use_seeded_tenant_route_fallback(db_session, monkeypatch):
    """Host YAML route grants authorize core's concrete lifecycle requests."""
    user = _provision_tenant_role(db_session, username="route-lifecycle", group_name="editor")
    policy = HostAuthorizationPolicy()
    monkeypatch.setattr("m8flow_backend.authorization.current_tenant_id_or_none", lambda: _TENANT_ID)

    for command in ("process.suspend", "process.resume", "process.retry", "process.terminate"):
        for resource_id in (
            42,
            "42",
            "/process-instances/42",
            "process-instances/42",
            "/v1.0/process-instances/42",
            "7f5c5b9e-7c8e-4df5-bf4e-6c4e9e8d4c21",
        ):
            request = build_authorization_request(
                tenant_id=_TENANT_ID,
                actor_user_id=user.id,
                command_key=command,
                resource_id=resource_id,
            )

            assert policy.authorize(db_session, request).allowed is True, (
                command,
                resource_id,
            )
        assert _resource_path_permitted(
            db_session, user, "execute", "/process-instances/42"
        ) is True

    task_retry = build_authorization_request(
        tenant_id=_TENANT_ID,
        actor_user_id=user.id,
        command_key="task.retry",
        resource_id=42,
    )
    assert policy.authorize(db_session, task_retry).allowed is True


def test_lifecycle_commands_reject_legacy_create_requests(db_session):
    """Mixed-version workers cannot turn a legacy create request into lifecycle access."""
    user = _provision_tenant_role(db_session, username="legacy-lifecycle", group_name="editor")
    policy = HostAuthorizationPolicy()

    for command in ("process.suspend", "process.resume", "process.retry", "process.terminate"):
        request = build_authorization_request(
            tenant_id=_TENANT_ID,
            actor_user_id=user.id,
            command_key=command,
            permission="create",
            resource_id=42,
        )

        decision = policy.authorize(db_session, request)
        assert decision.allowed is False
        assert decision.reason == "lifecycle_requires_execute"


def test_lifecycle_execute_request_reports_stale_create_grant(db_session):
    """Stale lifecycle data gets an actionable migration diagnostic, not access."""
    user = _provision_tenant_role(db_session, username="stale-lifecycle", group_name="stale-lifecycle")
    group = next(group for group in user.groups if group.identifier == f"{_TENANT_ID}:stale-lifecycle")
    principal = find_or_create_principal_for_group(db_session, group_id=group.id)
    target = db_session.scalars(
        select(PermissionTargetModel).where(
            PermissionTargetModel.command == "process.suspend",
            PermissionTargetModel.resource_type == "tenant",
            PermissionTargetModel.resource_id == "/process-instances/%",
        )
    ).one()
    db_session.add(
        PermissionAssignmentModel(
            principal_id=principal.id,
            permission_target_id=target.id,
            permission="create",
            grant_type="permit",
        )
    )
    db_session.commit()
    request = build_authorization_request(
        tenant_id=_TENANT_ID,
        actor_user_id=user.id,
        command_key="process.suspend",
        resource_id=42,
    )

    decision = HostAuthorizationPolicy().authorize(db_session, request)

    assert decision.allowed is False
    assert decision.reason == "lifecycle_permissions_migration_required"
