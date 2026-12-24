# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import m8flow_core.api  # noqa: F401  (prime core import order; avoids a
# circular import when import_yaml -> ensure_v1_role pulls core's authorization
# service in isolation, outside the app bootstrap the other tests rely on)

from m8flow_backend import identity


def test_ensure_membership_replaces_fields(db_session):
    tenant_a = identity.ensure_tenant(db_session, tenant_id="aaa", slug="alpha")
    tenant_b = identity.ensure_tenant(db_session, tenant_id="bbb", slug="beta")
    user = identity.ensure_user(
        db_session, username="editor", service="https://kc/realms/m8flow", service_id="e1"
    )
    identity.ensure_membership(db_session, user, tenant_a)
    assert user.realm_identifier == "aaa"
    assert user.external_org_id == "alpha"
    identity.ensure_membership(db_session, user, tenant_b)
    assert user.realm_identifier == "bbb"
    assert user.external_org_id == "beta"


def test_ensure_user_refreshes_email_from_idp_but_never_blanks_it(db_session):
    kwargs = {"username": "admin", "service": "https://kc/realms/m8flow", "service_id": "a1"}
    user = identity.ensure_user(db_session, email="admin@example.com", **kwargs)

    assert identity.ensure_user(db_session, email="admin@real.test", **kwargs) is user
    assert user.email == "admin@real.test"

    identity.ensure_user(db_session, email=None, **kwargs)
    identity.ensure_user(db_session, email="", **kwargs)
    assert user.email == "admin@real.test"


def test_unprefixed_groups_except_super_admin_are_ignored(db_session):
    tenant = identity.ensure_tenant(db_session, tenant_id="t1", slug="t1")
    user = identity.ensure_user(
        db_session, username="editor", service="https://kc/realms/m8flow", service_id="e1"
    )
    identity.ensure_membership(db_session, user, tenant)
    identity.sync_groups(
        db_session,
        user=user,
        group_identifiers=["editor", "super-admin", "t1:editor"],
        tenant_id="t1",
    )
    db_session.flush()
    db_session.refresh(user)
    identifiers = {group.identifier for group in user.groups}
    assert "super-admin" in identifiers
    assert "t1:editor" in identifiers
    assert "editor" not in identifiers


def test_lane_group_assignment_is_idempotent_and_uses_lane_group(db_session):
    from m8flow_core.models.group import GroupModel
    from m8flow_core.models.user_group_assignment import UserGroupAssignmentModel
    from m8flow_core.services.lane_assignment import resolve_lane_assignment_id
    from sqlalchemy import select

    tenant = identity.ensure_tenant(db_session, tenant_id="t1", slug="t1")
    user = identity.ensure_user(
        db_session, username="submitter", service="https://kc/realms/m8flow", service_id="s1"
    )
    identity.ensure_membership(db_session, user, tenant)

    assert identity.sync_lane_groups(
        db_session,
        user=user,
        tenant_id=tenant.id,
        lane_group_identifiers=["Submitters"],
    ) is True
    db_session.commit()

    # A repeated login synchronization is a no-op and must not create a second
    # assignment. The lane assignment must remain attached to the deterministic
    # lane group, not to the separate RBAC group with the same identifier.
    assert identity.sync_lane_groups(
        db_session,
        user=user,
        tenant_id=tenant.id,
        lane_group_identifiers=["Submitters"],
    ) is False

    lane_group_id = resolve_lane_assignment_id("Submitters", tenant.id)
    lane_group = db_session.get(GroupModel, lane_group_id)
    assert lane_group is not None
    assignments = db_session.scalars(
        select(UserGroupAssignmentModel).where(
            UserGroupAssignmentModel.user_id == user.id,
            UserGroupAssignmentModel.group_id == lane_group_id,
        )
    ).all()
    assert len(assignments) == 1


def _start_grant_permissions(db_session, tenant_id: str, group_suffix: str) -> set[str]:
    from m8flow_core.models.group import GroupModel
    from m8flow_core.models.permission_assignment import PermissionAssignmentModel
    from m8flow_core.models.permission_target import PermissionTargetModel
    from m8flow_core.models.principal import PrincipalModel
    from sqlalchemy import select

    rows = db_session.execute(
        select(PermissionAssignmentModel.permission)
        .join(PrincipalModel, PrincipalModel.id == PermissionAssignmentModel.principal_id)
        .join(GroupModel, GroupModel.id == PrincipalModel.group_id)
        .join(
            PermissionTargetModel,
            PermissionTargetModel.id == PermissionAssignmentModel.permission_target_id,
        )
        .where(
            GroupModel.identifier == f"{tenant_id}:{group_suffix}",
            PermissionTargetModel.resource_type == "tenant",
            PermissionTargetModel.resource_id == "/process-models/%",
            PermissionTargetModel.command == "process.start",
        )
    ).all()
    return {r[0] for r in rows}


def test_import_yaml_is_idempotent_and_expands_macros(db_session):
    """Re-running import_yaml must not raise (the (uri, command) unique
    constraint bug) and must seed the PM:ALL macro as /process-models/% with
    the `start` action for run-all-process-models."""
    identity.ensure_tenant(db_session, tenant_id="t1", slug="t1")

    identity.import_yaml(db_session, tenant_id="t1")
    db_session.flush()
    first = _start_grant_permissions(db_session, "t1", "editor")
    assert "start" in first, f"expected a start grant, got {first}"

    # Second run is a no-op re-sync — previously raised UniqueViolation.
    identity.import_yaml(db_session, tenant_id="t1")
    db_session.flush()
    assert _start_grant_permissions(db_session, "t1", "editor") == first


def test_import_yaml_uses_core_authorization_identity_fields(db_session):
    """YAML seeding uses core's canonical group and target helpers.

    Legacy route patterns are represented as explicit core resource pairs,
    while the group receives core's stable authorization key.
    """
    from m8flow_core.models.group import GroupModel
    from m8flow_core.models.permission_target import PermissionTargetModel
    from sqlalchemy import select

    identity.ensure_tenant(db_session, tenant_id="t1", slug="t1")
    identity.import_yaml(db_session, tenant_id="t1")
    db_session.flush()

    group = db_session.scalar(select(GroupModel).where(GroupModel.identifier == "t1:editor"))
    assert group is not None
    assert group.authorization_key == "authorization:t1:editor"

    target = db_session.scalar(
        select(PermissionTargetModel).where(
            PermissionTargetModel.resource_type == "tenant",
            PermissionTargetModel.resource_id == "/process-models/%",
            PermissionTargetModel.command == "process.start",
        )
    )
    assert target is not None
    assert target.resource_type == "tenant"
    assert target.resource_id == "/process-models/%"


def test_import_yaml_supports_core_resource_targets(db_session, tmp_path):
    from m8flow_core.models.permission_target import PermissionTargetModel
    from sqlalchemy import select

    permissions = tmp_path / "permissions.yml"
    permissions.write_text(
        """groups:\n  viewer:\n    users: []\npermissions:\n  read-one-model:\n    groups: [viewer]\n    actions: [read]\n    uri: /process-models/42\n    resource_type: process_model\n    resource_id: 42\n""",
        encoding="utf-8",
    )
    identity.ensure_tenant(db_session, tenant_id="t1", slug="t1")
    identity.import_yaml(db_session, tenant_id="t1", yaml_path=str(permissions))
    db_session.flush()

    target = db_session.scalar(
        select(PermissionTargetModel).where(
            PermissionTargetModel.resource_type == "process_model",
            PermissionTargetModel.resource_id == "42",
        )
    )
    assert target is not None
    assert target.resource_id == "42"


def test_rbac_group_does_not_reuse_existing_lane_group(db_session):
    from m8flow_core.models.group import GroupModel
    from sqlalchemy import select

    lane_group = GroupModel(
        id=9001,
        name="t1:Submitters",
        identifier="t1:Submitters",
        authorization_key="authorization:lane:9001",
    )
    db_session.add(lane_group)
    db_session.flush()

    rbac_group = identity.ensure_group(db_session, "t1:Submitters")
    db_session.flush()

    assert rbac_group.id != lane_group.id
    assert rbac_group.authorization_key == "authorization:t1:Submitters"
    assert db_session.scalars(
        select(GroupModel).where(GroupModel.identifier == "t1:Submitters")
    ).all() == [lane_group, rbac_group]


def test_import_yaml_grants_to_rbac_group_when_lane_identifier_collides(db_session, tmp_path):
    from m8flow_core.models.group import GroupModel
    from m8flow_core.models.permission_assignment import PermissionAssignmentModel
    from m8flow_core.models.permission_target import PermissionTargetModel
    from m8flow_core.models.principal import PrincipalModel
    from sqlalchemy import select

    lane_group = GroupModel(
        id=9002,
        name="t1:Submitters",
        identifier="t1:Submitters",
        authorization_key="authorization:lane:9002",
    )
    db_session.add(lane_group)
    db_session.flush()

    permissions = tmp_path / "permissions.yml"
    permissions.write_text(
        """groups:\n  Submitters:\n    users: []\npermissions:\n  submit:\n    groups: [Submitters]\n    actions: [start]\n    uri: /process-models/%\n    command: process.start\n""",
        encoding="utf-8",
    )
    identity.ensure_tenant(db_session, tenant_id="t1", slug="t1")
    identity.import_yaml(db_session, tenant_id="t1", yaml_path=str(permissions))
    db_session.flush()

    groups = db_session.scalars(
        select(GroupModel).where(GroupModel.identifier == "t1:Submitters").order_by(GroupModel.id)
    ).all()
    assert len(groups) == 2
    rbac_group = next(group for group in groups if group.authorization_key == "authorization:t1:Submitters")
    principal = db_session.scalar(
        select(PrincipalModel).where(PrincipalModel.group_id == rbac_group.id)
    )
    assert principal is not None
    target = db_session.scalar(
        select(PermissionTargetModel).where(
            PermissionTargetModel.resource_type == "tenant",
            PermissionTargetModel.resource_id == "/process-models/%",
            PermissionTargetModel.command == "process.start",
        )
    )
    assert target is not None
    assignment = db_session.scalar(
        select(PermissionAssignmentModel).where(
            PermissionAssignmentModel.principal_id == principal.id,
            PermissionAssignmentModel.permission_target_id == target.id,
            PermissionAssignmentModel.permission == "start",
        )
    )
    assert assignment is not None


def test_import_yaml_does_not_lookup_permission_target_per_grant(db_session):
    """Second import_yaml must reuse a cached target list, not SELECT by uri."""
    from sqlalchemy import event

    identity.ensure_tenant(db_session, tenant_id="t1", slug="t1")
    identity.import_yaml(db_session, tenant_id="t1")
    db_session.flush()

    statements: list[str] = []
    engine = db_session.get_bind()

    def _before(_conn, _cursor, statement, _parameters, _context, _executemany):
        statements.append(" ".join(statement.split()))

    event.listen(engine, "before_cursor_execute", _before)
    try:
        identity.import_yaml(db_session, tenant_id="t1")
        db_session.flush()
    finally:
        event.remove(engine, "before_cursor_execute", _before)

    by_uri = [
        sql
        for sql in statements
        if "permission_target.resource_id =" in sql.replace('"', "")
    ]
    # Leftover lookups are core `ensure_v1_role`, not per-YAML-grant `grant()`.
    assert len(by_uri) < 20, (len(by_uri), by_uri[:2])


def test_import_yaml_does_not_repeat_group_lookups_within_a_pass(db_session):
    """Each YAML role used to be SELECTed once per permission spec (~400
    group/principal round-trips). Memoize per pass so a re-import stays
    bounded.
    """
    from sqlalchemy import event

    identity.ensure_tenant(db_session, tenant_id="t1", slug="t1")
    identity.import_yaml(db_session, tenant_id="t1")
    db_session.flush()

    statements: list[str] = []
    engine = db_session.get_bind()

    def _before(_conn, _cursor, statement, _parameters, _context, _executemany):
        statements.append(" ".join(statement.split()))

    event.listen(engine, "before_cursor_execute", _before)
    try:
        identity.import_yaml(db_session, tenant_id="t1")
        db_session.flush()
    finally:
        event.remove(engine, "before_cursor_execute", _before)

    compacted = [sql.replace('"', "").lower() for sql in statements]
    group_by_identifier = [
        sql for sql in compacted if "from group" in sql and "identifier" in sql
    ]
    principal_by_group = [
        sql for sql in compacted if "from principal" in sql and "group_id" in sql
    ]
    assert len(statements) < 80, len(statements)
    # Bounded, not per spec: core's ensure_v1_role adds one lookup per V1 admin command.
    assert len(group_by_identifier) < 25, (len(group_by_identifier), group_by_identifier[:2])
    assert len(principal_by_group) < 25, (len(principal_by_group), principal_by_group[:2])


def test_tenant_permission_seed_version_recorded_after_import(db_session):
    identity.ensure_tenant(db_session, tenant_id="t1", slug="t1")
    assert identity.tenant_permission_seed_current(db_session, tenant_id="t1") is False
    identity.import_yaml(db_session, tenant_id="t1")
    db_session.flush()
    assert identity.tenant_permission_seed_current(db_session, tenant_id="t1") is True
    assert identity.missing_lifecycle_execute_grants(db_session, tenant_id="t1") == ()
    assert identity.missing_task_execute_grants(db_session, tenant_id="t1") == ()
    assert identity.missing_mcp_tools_grants(db_session, tenant_id="t1") == ()
    assert identity.tenant_permission_seed_current(db_session, tenant_id="other") is False


def test_custom_yaml_import_does_not_mark_canonical_permission_seed_current(db_session, tmp_path):
    identity.ensure_tenant(db_session, tenant_id="custom-yaml-tenant", slug="custom-yaml-tenant")
    custom_permissions = tmp_path / "custom-permissions.yml"
    custom_permissions.write_text(
        "groups: {}\npermissions: {}\n",
        encoding="utf-8",
    )

    identity.import_yaml(
        db_session,
        tenant_id="custom-yaml-tenant",
        yaml_path=str(custom_permissions),
    )
    db_session.flush()

    assert identity.tenant_permission_seed_current(
        db_session, tenant_id="custom-yaml-tenant"
    ) is False


def test_v1_permission_seed_is_upgraded_to_current_grants(db_session):
    from m8flow_backend.models.tenant_permission_seed import M8flowTenantPermissionSeedModel

    tenant_id = "tenant-with-v1-seed"
    identity.ensure_tenant(db_session, tenant_id=tenant_id, slug=tenant_id)
    db_session.add(
        M8flowTenantPermissionSeedModel(m8f_tenant_id=tenant_id, seed_version=1)
    )
    db_session.flush()

    assert identity.tenant_permission_seed_current(db_session, tenant_id=tenant_id) is False
    identity.import_yaml(db_session, tenant_id=tenant_id)
    db_session.flush()

    assert identity.tenant_permission_seed_current(db_session, tenant_id=tenant_id) is True
    assert identity.missing_home_task_count_grants(db_session, tenant_id=tenant_id) == ()
    assert identity.missing_task_review_read_grants(db_session, tenant_id=tenant_id) == ()
    assert identity.missing_task_review_submit_grants(db_session, tenant_id=tenant_id) == ()


def test_existing_permission_seed_is_upgraded_for_manual_task_retry(db_session):
    from m8flow_core.models.group import GroupModel
    from m8flow_core.models.permission_assignment import PermissionAssignmentModel
    from m8flow_core.models.permission_target import PermissionTargetModel
    from m8flow_core.models.principal import PrincipalModel
    from m8flow_backend.models.tenant_permission_seed import M8flowTenantPermissionSeedModel
    from sqlalchemy import select

    tenant_id = "tenant-without-task-retry-grant"
    identity.ensure_tenant(db_session, tenant_id=tenant_id, slug=tenant_id)
    db_session.add(M8flowTenantPermissionSeedModel(m8f_tenant_id=tenant_id, seed_version=12))
    db_session.flush()

    assert identity.tenant_permission_seed_current(db_session, tenant_id=tenant_id) is False
    identity.import_yaml(db_session, tenant_id=tenant_id)
    db_session.flush()

    task_retry_grants = db_session.scalars(
        select(PermissionTargetModel.resource_id)
        .join(PermissionAssignmentModel, PermissionAssignmentModel.permission_target_id == PermissionTargetModel.id)
        .join(PrincipalModel, PrincipalModel.id == PermissionAssignmentModel.principal_id)
        .join(GroupModel, GroupModel.id == PrincipalModel.group_id)
        .where(GroupModel.identifier.in_((f"{tenant_id}:editor", f"{tenant_id}:tenant-admin")))
        .where(PermissionTargetModel.command == "task.retry")
        .where(PermissionAssignmentModel.permission == "execute")
        .where(PermissionAssignmentModel.grant_type == "permit")
    ).all()
    assert task_retry_grants == [
        "/process-instances/%/task-runs/%/retry",
        "/process-instances/%/task-runs/%/retry",
    ]
    assert identity.tenant_permission_seed_current(db_session, tenant_id=tenant_id) is True
    assert identity.missing_lifecycle_execute_grants(db_session, tenant_id=tenant_id) == ()


def test_permission_seed_version_survives_removed_mcp_tools_grant(db_session):
    """A grant removed after seeding must not trigger another canonical YAML import."""
    from m8flow_core.models.group import GroupModel
    from m8flow_core.models.permission_assignment import PermissionAssignmentModel
    from m8flow_core.models.permission_target import PermissionTargetModel
    from m8flow_core.models.principal import PrincipalModel
    from sqlalchemy import select

    identity.ensure_tenant(db_session, tenant_id="t1", slug="t1")
    identity.import_yaml(db_session, tenant_id="t1")
    db_session.flush()

    assignment = db_session.scalars(
        select(PermissionAssignmentModel)
        .join(PermissionTargetModel, PermissionTargetModel.id == PermissionAssignmentModel.permission_target_id)
        .join(PrincipalModel, PrincipalModel.id == PermissionAssignmentModel.principal_id)
        .join(GroupModel, GroupModel.id == PrincipalModel.group_id)
        .where(GroupModel.identifier == "t1:tenant-admin")
        .where(PermissionTargetModel.resource_id == "/m8flow/mcp-tools/execute")
    ).first()
    assert assignment is not None
    db_session.delete(assignment)
    db_session.flush()

    assert identity.missing_mcp_tools_grants(db_session, tenant_id="t1") == ("t1:tenant-admin:create",)
    assert identity.tenant_permission_seed_current(db_session, tenant_id="t1") is True


def test_permission_seed_version_survives_removed_lifecycle_grant(db_session):
    from m8flow_core.models.group import GroupModel
    from m8flow_core.models.permission_assignment import PermissionAssignmentModel
    from m8flow_core.models.permission_target import PermissionTargetModel
    from m8flow_core.models.principal import PrincipalModel
    from sqlalchemy import select

    identity.ensure_tenant(db_session, tenant_id="t1", slug="t1")
    identity.import_yaml(db_session, tenant_id="t1")
    db_session.flush()

    assignment = db_session.scalars(
        select(PermissionAssignmentModel)
        .join(
            PermissionTargetModel,
            PermissionTargetModel.id == PermissionAssignmentModel.permission_target_id,
        )
        .join(
            PrincipalModel,
            PrincipalModel.id == PermissionAssignmentModel.principal_id,
        )
        .join(
            GroupModel,
            GroupModel.id == PrincipalModel.group_id,
        )
        .where(GroupModel.identifier == "t1:editor")
        .where(PermissionAssignmentModel.permission == "execute")
        .where(PermissionTargetModel.command == "process.resume")
    ).first()
    assert assignment is not None
    db_session.delete(assignment)
    db_session.flush()

    assert identity.tenant_permission_seed_current(db_session, tenant_id="t1") is True


def test_lifecycle_grant_marker_requires_tenant_admin_permissions(db_session):
    from m8flow_core.models.group import GroupModel
    from m8flow_core.models.permission_assignment import PermissionAssignmentModel
    from m8flow_core.models.permission_target import PermissionTargetModel
    from m8flow_core.models.principal import PrincipalModel
    from sqlalchemy import select

    identity.ensure_tenant(db_session, tenant_id="t1", slug="t1")
    identity.import_yaml(db_session, tenant_id="t1")
    db_session.flush()

    assignment = db_session.scalars(
        select(PermissionAssignmentModel)
        .join(
            PermissionTargetModel,
            PermissionTargetModel.id == PermissionAssignmentModel.permission_target_id,
        )
        .join(PrincipalModel, PrincipalModel.id == PermissionAssignmentModel.principal_id)
        .join(GroupModel, GroupModel.id == PrincipalModel.group_id)
        .where(GroupModel.identifier == "t1:tenant-admin")
        .where(PermissionAssignmentModel.permission == "execute")
        .where(PermissionTargetModel.command == "process.resume")
    ).first()
    assert assignment is not None
    db_session.delete(assignment)
    db_session.flush()

    missing = identity.missing_lifecycle_execute_grants(db_session, tenant_id="t1")
    assert missing == ("t1:tenant-admin:process.resume",)
    assert identity.tenant_permission_seed_current(db_session, tenant_id="t1") is True


def test_permission_seed_version_survives_removed_task_execute_grant(db_session):
    from m8flow_core.models.group import GroupModel
    from m8flow_core.models.permission_assignment import PermissionAssignmentModel
    from m8flow_core.models.permission_target import PermissionTargetModel
    from m8flow_core.models.principal import PrincipalModel
    from sqlalchemy import select

    identity.ensure_tenant(db_session, tenant_id="t1", slug="t1")
    identity.import_yaml(db_session, tenant_id="t1")
    db_session.flush()

    assignment = db_session.scalars(
        select(PermissionAssignmentModel)
        .join(
            PermissionTargetModel,
            PermissionTargetModel.id == PermissionAssignmentModel.permission_target_id,
        )
        .join(PrincipalModel, PrincipalModel.id == PermissionAssignmentModel.principal_id)
        .join(GroupModel, GroupModel.id == PrincipalModel.group_id)
        .where(GroupModel.identifier == "t1:submitter")
        .where(PermissionAssignmentModel.permission == "execute")
        .where(PermissionTargetModel.command == "execute")
        .where(PermissionTargetModel.resource_type == "tenant")
        .where(PermissionTargetModel.resource_id == "/tasks/%")
    ).first()
    assert assignment is not None
    db_session.delete(assignment)
    db_session.flush()

    assert identity.missing_task_execute_grants(db_session, tenant_id="t1") == (
        "t1:submitter:execute",
    )
    assert identity.tenant_permission_seed_current(db_session, tenant_id="t1") is True


def test_permission_seed_version_survives_removed_process_start_grant(db_session):
    from m8flow_core.models.group import GroupModel
    from m8flow_core.models.permission_assignment import PermissionAssignmentModel
    from m8flow_core.models.permission_target import PermissionTargetModel
    from m8flow_core.models.principal import PrincipalModel
    from sqlalchemy import select

    identity.ensure_tenant(db_session, tenant_id="t1", slug="t1")
    identity.import_yaml(db_session, tenant_id="t1")
    db_session.flush()

    assignment = db_session.scalars(
        select(PermissionAssignmentModel)
        .join(
            PermissionTargetModel,
            PermissionTargetModel.id == PermissionAssignmentModel.permission_target_id,
        )
        .join(PrincipalModel, PrincipalModel.id == PermissionAssignmentModel.principal_id)
        .join(GroupModel, GroupModel.id == PrincipalModel.group_id)
        .where(GroupModel.identifier == "t1:editor")
        .where(PermissionAssignmentModel.permission == "start")
        .where(PermissionTargetModel.command == "process.start")
        .where(PermissionTargetModel.resource_type == "tenant")
        .where(PermissionTargetModel.resource_id == "/process-models/%")
    ).first()
    assert assignment is not None
    db_session.delete(assignment)
    db_session.flush()

    assert identity.missing_process_start_grants(db_session, tenant_id="t1") == (
        "t1:editor:process.start",
    )
    assert identity.tenant_permission_seed_current(db_session, tenant_id="t1") is True
