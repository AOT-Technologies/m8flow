# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

from flask import g
from sqlalchemy import or_, and_

from m8flow_backend.authorization import actor_is_super_admin, user_has_permission
from m8flow_core.models.user import UserModel

from m8flow_backend.models.template import TemplateModel, TemplateVisibility


class TemplateAuthorizationService:
    """Visibility and edit rules for templates."""

    @staticmethod
    def _is_super_admin_request(user: UserModel | None = None) -> bool:
        return actor_is_super_admin(user or getattr(g, "user", None))

    @staticmethod
    def _tenant_id() -> str | None:
        return getattr(g, "m8flow_tenant_id", None)

    @classmethod
    def _is_current_tenant_template(cls, template: TemplateModel) -> bool:
        tenant_id = cls._tenant_id()
        return tenant_id is not None and tenant_id == template.m8f_tenant_id

    @classmethod
    def has_admin_permission(cls, user: UserModel | None, permission: str) -> bool:
        """Check if user has admin-level permission on templates via RBAC.

        Delegates to `user_has_permission()` (m8flow_backend.authorization)
        instead of inspecting group membership directly.
        """
        if user is None:
            return False
        try:
            return user_has_permission(
                user, permission, "/m8flow/admin/templates"
            )
        except Exception:
            return False

    @classmethod
    def can_admin_template(cls, template: TemplateModel, user: UserModel | None, permission: str) -> bool:
        """Template admin writes (delete, restore) apply only to the active tenant's templates.

        A PUBLIC template from another tenant is readable, never manageable.
        """
        return cls._is_current_tenant_template(template) and cls.has_admin_permission(user, permission)

    @classmethod
    def is_owner(cls, template: TemplateModel, user: UserModel | None) -> bool:
        """The caller created the template and is acting in its tenant.

        A PUBLIC template is readable from other tenants; its creator manages it
        only from the template's own tenant.
        """
        return (
            user is not None
            and template.created_by == user.username
            and cls._is_current_tenant_template(template)
        )

    @classmethod
    def is_private_owner(cls, template: TemplateModel, user: UserModel | None) -> bool:
        """Private templates are managed by their creator as well as the tenant-admin."""
        return template.is_private() and cls.is_owner(template, user)

    @classmethod
    def can_view(cls, template: TemplateModel, user: UserModel | None = None) -> bool:
        tenant_id = cls._tenant_id()

        # Admin can view any template in their tenant.
        if (
            user is not None
            and cls.has_admin_permission(user, "read")
            and tenant_id is not None
            and tenant_id == template.m8f_tenant_id
        ):
            return True

        if cls._is_super_admin_request(user=user):
            return True

        # Deleted templates are no longer shared outside their owning tenant.
        if template.is_deleted and not cls._is_current_tenant_template(template):
            return False

        if template.is_public():
            return True

        if template.is_tenant_visible():
            return tenant_id is not None and tenant_id == template.m8f_tenant_id

        if template.is_private():
            return (
                user is not None
                and template.created_by == user.username
                and tenant_id is not None
                and tenant_id == template.m8f_tenant_id
            )
        return False

    @classmethod
    def can_edit(cls, template: TemplateModel, user: UserModel | None = None) -> bool:
        if cls._is_super_admin_request(user=user):
            # Master-realm super-admin is intentionally read-only across tenants.
            return False

        if user is None:
            return False

        if not cls._is_current_tenant_template(template):
            return False

        # Owner can edit: in-place if unpublished, or create new version if published
        if template.created_by == user.username:
            return True

        # Permission check (Spiff permissions are CRUD: create/read/update/delete).
        try:
            if user_has_permission(user, "update",  "/m8flow/templates"):
                return True
        except Exception:
            # Fallback to owner-only if permission system is not configured for templates
            return False

        return False

    @classmethod
    def filter_query_by_visibility(cls, query, user: UserModel | None = None):
        """Apply visibility filters for the current tenant/user."""
        if cls._is_super_admin_request(user=user):
            return query

        tenant_id = cls._tenant_id()
        if tenant_id is None:
            # Without tenant context, only live public templates are visible.
            return query.filter(
                TemplateModel.visibility == TemplateVisibility.public.value,
                TemplateModel.is_deleted.is_(False),
            )

        query = query.filter(or_(
            TemplateModel.is_deleted.is_(False),
            TemplateModel.m8f_tenant_id == tenant_id,
        ))

        # PUBLIC or same-tenant TENANT; PRIVATE only for owner
        conditions = [
            TemplateModel.visibility == TemplateVisibility.public.value,
            and_(
                TemplateModel.visibility == TemplateVisibility.tenant.value,
                TemplateModel.m8f_tenant_id == tenant_id
            ),
        ]
        if user is not None:
            if cls.has_admin_permission(user, "read"):
                conditions.append(
                    and_(
                        TemplateModel.visibility == TemplateVisibility.private.value,
                        TemplateModel.m8f_tenant_id == tenant_id,
                    )
                )
            else:
                conditions.append(
                    and_(
                        TemplateModel.visibility == TemplateVisibility.private.value,
                        TemplateModel.m8f_tenant_id == tenant_id,
                        TemplateModel.created_by == user.username
                    )
                )
        return query.filter(or_(*conditions))
