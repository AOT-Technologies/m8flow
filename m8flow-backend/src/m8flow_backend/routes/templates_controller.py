# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import json
import re
from urllib.parse import quote, unquote

from flask import Response, jsonify, request, g

from m8flow_backend import catalog
from m8flow_backend.auth import require_catalog_write_tenant_id
from m8flow_backend.authorization.decorators import require_permission
from m8flow_backend.db import db
from m8flow_backend.errors import ApiError

from m8flow_backend.models.m8flow_tenant import M8flowTenantModel
from m8flow_backend.models.template import TemplateModel
from m8flow_backend.services.template_service import TemplateService


# HTTP header values are ASCII/latin-1 only, so clients that need non-ASCII
# metadata (e.g. "Café approvals") percent-encode every X-Template-* value as
# UTF-8 and announce it with this header. Without it, values are read as-is.
TEMPLATE_HEADER_ENCODING = "X-Template-Header-Encoding"


def _template_header(req, name: str, default: str | None = None) -> str | None:
    value = req.headers.get(name)
    if value is None:
        return default
    if req.headers.get(TEMPLATE_HEADER_ENCODING, "").strip().lower() == "percent":
        return unquote(value, encoding="utf-8", errors="replace")
    return value


def _safe_content_disposition(filename: str) -> dict[str, str]:
    """Build Content-Disposition header safe from injection (RFC 5987)."""
    safe = quote(filename, safe="")
    return {"Content-Disposition": f"attachment; filename*=UTF-8''{safe}"}


def _serialize_template(
    template: TemplateModel,
    include_bpmn: bool = True,
    tenant_details_by_id: dict[str, dict[str, str]] | None = None,
) -> dict:
    """Serialize template with optional BPMN content. Includes files list from template.files."""
    files_list = template.files or []
    tenant_id = template.m8f_tenant_id
    result = {
        "id": template.id,
        "templateKey": template.template_key,
        "version": template.version,
        "name": template.name,
        "description": template.description,
        "tags": template.tags,
        "category": template.category,
        "tenantId": tenant_id,
        "visibility": template.visibility,
        "files": [
            {"fileType": e.get("file_type", "bpmn"), "fileName": e.get("file_name", "")}
            for e in files_list
        ],
        "isPublished": template.is_published,
        "isDeleted": template.is_deleted if hasattr(template, 'is_deleted') else False,
        "status": "published" if template.is_published else (template.status or "draft"),
        "createdBy": template.created_by,
        "modifiedBy": template.modified_by,
        "createdAt": template.created_at.isoformat() if template.created_at else None,
        "updatedAt": template.updated_at.isoformat() if template.updated_at else None,
    }
    if tenant_details_by_id and tenant_id in tenant_details_by_id:
        result["tenant"] = tenant_details_by_id[tenant_id]

    if include_bpmn:
        try:
            bpmn_bytes = TemplateService.get_first_bpmn_content(template)
            result["bpmnContent"] = bpmn_bytes.decode("utf-8") if bpmn_bytes else None
        except Exception:
            result["bpmnContent"] = None
    return result


# Every route gates on the role grants for /m8flow/templates in m8flow.yml;
# TemplateService then applies visibility and ownership on top.
@require_permission()
def template_list():
    latest_only = request.args.get("latest_only", "true").lower() != "false"
    category = request.args.get("category")
    tag = request.args.get("tag")  # Single tag or comma-separated
    owner = request.args.get("owner")  # created_by username
    visibility = request.args.get("visibility")  # PRIVATE, TENANT, PUBLIC
    search = request.args.get("search")  # Text search in name/description
    template_key = request.args.get("template_key")
    published_only = request.args.get("published_only", "false").lower() == "true"
    include_deleted = request.args.get("include_deleted", "false").lower() == "true"
    deleted_only = request.args.get("deleted_only", "false").lower() == "true"
    sort_by = request.args.get("sort_by")  # created, name
    order = request.args.get("order", "desc").lower()
    if order not in ("asc", "desc"):
        order = "desc"
    # Super Admin tenant filter: only respected when the caller is super admin
    filter_tenant_id = request.args.get("tenantId") or request.args.get("tenant_id")

    # Pagination params
    try:
        page = max(1, int(request.args.get("page", 1)))
    except (ValueError, TypeError):
        page = 1
    try:
        per_page = max(1, min(int(request.args.get("per_page", 10)), 100))
    except (ValueError, TypeError):
        per_page = 10

    user = getattr(g, "user", None)
    templates, pagination = TemplateService.list_templates(
        user=user,
        tenant_id=getattr(g, "m8flow_tenant_id", None),
        filter_tenant_id=filter_tenant_id,
        latest_only=latest_only,
        category=category,
        tag=tag,
        owner=owner,
        visibility=visibility,
        search=search,
        template_key=template_key,
        published_only=published_only,
        include_deleted=include_deleted,
        deleted_only=deleted_only,
        sort_by=sort_by,
        order=order,
        page=page,
        per_page=per_page,
    )
    tenant_ids = sorted({t.m8f_tenant_id for t in templates if t.m8f_tenant_id})
    tenant_details_by_id: dict[str, dict[str, str]] = {}
    if tenant_ids:
        tenants = (
            db.session.query(M8flowTenantModel).filter(M8flowTenantModel.id.in_(tenant_ids))
            .all()
        )
        tenant_details_by_id = {
            tenant.id: {"id": tenant.id, "name": tenant.name, "slug": tenant.slug}
            for tenant in tenants
        }

    # For list responses, omit BPMN content for performance
    return jsonify({
        "results": [
            _serialize_template(t, include_bpmn=False, tenant_details_by_id=tenant_details_by_id)
            for t in templates
        ],
        "pagination": pagination,
    })


def _metadata_from_headers() -> dict:
    tags_raw = _template_header(request, "X-Template-Tags")
    tags = None
    if tags_raw:
        try:
            tags = json.loads(tags_raw)
        except json.JSONDecodeError:
            tags = [t.strip() for t in tags_raw.split(",") if t.strip()]
    return {
        "template_key": _template_header(request, "X-Template-Key"),
        "name": _template_header(request, "X-Template-Name"),
        "description": _template_header(request, "X-Template-Description"),
        "category": _template_header(request, "X-Template-Category"),
        "tags": tags,
        "visibility": _template_header(request, "X-Template-Visibility", "PRIVATE"),
        "status": _template_header(request, "X-Template-Status", "draft"),
        "is_published": _template_header(request, "X-Template-Is-Published", "false").lower() == "true",
        "version": _template_header(request, "X-Template-Version"),
    }


def _is_supported_legacy_xml_content_type() -> bool:
    """Accept application/xml with no parameters or a non-empty charset only."""
    content_type = request.headers.get("Content-Type", "").strip()
    return bool(
        re.fullmatch(
            r'application/xml(?:\s*;\s*charset\s*=\s*(?:[A-Za-z0-9._+-]+|"[A-Za-z0-9._+-]+"))?',
            content_type,
            flags=re.IGNORECASE,
        )
    )


@require_permission()
def template_create():
    user = getattr(g, "user", None)
    tenant_id = getattr(g, "m8flow_tenant_id", None)

    if request.content_type and "multipart/form-data" in (request.content_type or "").lower():
        metadata = _metadata_from_headers()
        if not metadata["template_key"] or not metadata["name"]:
            raise ApiError(
                "missing_fields",
                "X-Template-Key and X-Template-Name headers are required",
                status_code=400,
            )
        files_list = []
        for f in request.files.getlist("files"):
            if f and f.filename:
                content = f.read()
                if content:
                    files_list.append((f.filename, content))
        if not files_list:
            raise ApiError("missing_content", "At least one file is required", status_code=400)
        template = TemplateService.create_template_with_files(
            metadata=metadata,
            files=files_list,
            user=user,
            tenant_id=tenant_id,
        )
        return jsonify(_serialize_template(template)), 201

    if _is_supported_legacy_xml_content_type():
        metadata = _metadata_from_headers()
        if not metadata["template_key"] or not metadata["name"]:
            raise ApiError(
                "missing_fields",
                "X-Template-Key and X-Template-Name headers are required",
                status_code=400,
            )
        bpmn_bytes = request.get_data()
        if not bpmn_bytes:
            raise ApiError("missing_content", "BPMN XML content is required", status_code=400)
        template = TemplateService.create_template(
            bpmn_bytes=bpmn_bytes,
            metadata=metadata,
            user=user,
            tenant_id=tenant_id,
        )
        response = jsonify(_serialize_template(template))
        response.status_code = 201
        response.headers["Deprecation"] = "true"
        response.headers["Warning"] = '299 - "application/xml template creation is deprecated; use multipart/form-data"'
        return response

    raise ApiError(
        "unsupported_media_type",
        "Use multipart/form-data with X-Template-* headers, or the deprecated application/xml single-BPMN format "
        "(optionally with a charset parameter) with X-Template-* headers.",
        status_code=415,
    )


@require_permission()
def template_get_by_id(id: int):
    user = getattr(g, "user", None)
    include_contents = request.args.get("include_contents", "true").lower() == "true"
    include_deleted = request.args.get("include_deleted", "false").lower() == "true"
    template = TemplateService.get_template_by_id(id, user=user, include_deleted=include_deleted)
    if template is None:
        raise ApiError("not_found", "Template not found", status_code=404)
    return jsonify(_serialize_template(template, include_bpmn=include_contents))


def _updates_from_xml_headers(request) -> tuple[dict, bytes | None, str | None]:
    """Parse an XML-body template update: metadata comes from X-Template-* headers
    (all optional), and the request body is the BPMN content (also optional).
    """
    updates = {}
    if _template_header(request, "X-Template-Name"):
        updates["name"] = _template_header(request, "X-Template-Name")
    if _template_header(request, "X-Template-Description"):
        updates["description"] = _template_header(request, "X-Template-Description")
    if _template_header(request, "X-Template-Category"):
        updates["category"] = _template_header(request, "X-Template-Category")
    if _template_header(request, "X-Template-Tags"):
        tags = _template_header(request, "X-Template-Tags")
        try:
            updates["tags"] = json.loads(tags)
        except json.JSONDecodeError:
            updates["tags"] = [tag.strip() for tag in tags.split(",") if tag.strip()]
    if _template_header(request, "X-Template-Visibility"):
        updates["visibility"] = _template_header(request, "X-Template-Visibility")
    if _template_header(request, "X-Template-Status"):
        updates["status"] = _template_header(request, "X-Template-Status")

    bpmn_bytes = request.get_data() if request.get_data() else None
    bpmn_file_name = _template_header(request, "X-Template-File-Name") or None
    if bpmn_file_name:
        bpmn_file_name = bpmn_file_name.strip() or None

    return updates, bpmn_bytes, bpmn_file_name


@require_permission()
def template_update_by_id(id: int):
    user = getattr(g, "user", None)

    if request.content_type == "application/xml":
        updates, bpmn_bytes, bpmn_file_name = _updates_from_xml_headers(request)
        template = TemplateService.update_template_by_id(
            id,
            updates=updates,
            bpmn_bytes=bpmn_bytes,
            bpmn_file_name=bpmn_file_name,
            user=user
        )
    else:
        body = request.get_json(force=True, silent=True) or {}
        template = TemplateService.update_template_by_id(id, updates=body, user=user)

    return jsonify(_serialize_template(template))


@require_permission()
def template_get_bpmn(id: int):
    """Retrieve first BPMN file for a template."""
    user = getattr(g, "user", None)
    template = TemplateService.get_template_by_id(id, user=user)
    if template is None:
        raise ApiError("not_found", "Template not found", status_code=404)
    bpmn_bytes = TemplateService.get_first_bpmn_content(template)
    if not bpmn_bytes:
        raise ApiError("not_found", "BPMN file not found for this template", status_code=404)
    bpmn_name = "diagram.bpmn"
    for e in template.files or []:
        if e.get("file_type") == "bpmn":
            bpmn_name = e.get("file_name", bpmn_name)
            break
    return Response(
        bpmn_bytes,
        mimetype="application/xml",
        headers=_safe_content_disposition(bpmn_name),
    )


@require_permission()
def template_get_file(id: int, file_name: str):
    """Download a single file by name."""
    user = getattr(g, "user", None)
    template = TemplateService.get_template_by_id(id, user=user, include_deleted=True)
    if template is None:
        raise ApiError("not_found", "Template not found", status_code=404)
    found = None
    for e in template.files or []:
        if e.get("file_name") == file_name:
            found = e
            break
    if not found:
        raise ApiError("not_found", f"File not found: {file_name}", status_code=404)
    try:
        content = TemplateService.get_file_content(template, file_name)
    except ApiError:
        raise ApiError("not_found", f"File not found: {file_name}", status_code=404)
    mimetypes = {"bpmn": "application/xml", "json": "application/json", "dmn": "application/xml", "md": "text/markdown"}
    mime = mimetypes.get(found.get("file_type", ""), "application/octet-stream")
    return Response(
        content,
        mimetype=mime,
        headers=_safe_content_disposition(file_name),
    )


@require_permission()
def template_put_file(id: int, file_name: str):
    """Update a single file by name.

    If the template is published, a draft version is created/reused and the file is updated there.
    Returns the template that was actually updated (may be different from the requested ID if published).
    """
    user = getattr(g, "user", None)
    template = TemplateService.get_template_by_id(id, user=user)
    if template is None:
        raise ApiError("not_found", "Template not found", status_code=404)
    content = request.get_data()
    if not content:
        raise ApiError("missing_content", "Request body is required", status_code=400)
    updated_template = TemplateService.update_file_content(template, file_name, content, user=user)
    return jsonify(_serialize_template(updated_template)), 200


@require_permission()
def template_delete_file(id: int, file_name: str):
    """Delete a single file from the template.

    If the template is published, a draft version is created/reused and the file is deleted there.
    """
    user = getattr(g, "user", None)
    template = TemplateService.get_template_by_id(id, user=user)
    if template is None:
        raise ApiError("not_found", "Template not found", status_code=404)
    TemplateService.delete_file_from_template(template, file_name, user=user)
    return "", 204


@require_permission()
def template_export(id: int):
    """Export template as zip."""
    user = getattr(g, "user", None)
    zip_bytes, filename = TemplateService.export_template_zip(id, user=user)
    return Response(
        zip_bytes,
        mimetype="application/zip",
        headers=_safe_content_disposition(filename),
    )


@require_permission()
def template_import():
    """Import template from zip. Send zip as body or multipart file; metadata in X-Template-* headers."""
    user = getattr(g, "user", None)
    if request.content_type and "multipart/form-data" in (request.content_type or "").lower():
        f = request.files.get("file") or request.files.get("zip")
        if not f or not f.filename:
            raise ApiError("missing_content", "Upload a zip file (field 'file' or 'zip')", status_code=400)
        zip_bytes = f.read()
    else:
        zip_bytes = request.get_data()
    if not zip_bytes:
        raise ApiError("missing_content", "Zip file content is required", status_code=400)
    metadata = _metadata_from_headers()
    template = TemplateService.import_template_from_zip(
        zip_bytes=zip_bytes,
        metadata=metadata,
        user=user,
        tenant_id=getattr(g, "m8flow_tenant_id", None),
    )
    return jsonify(_serialize_template(template)), 201


@require_permission()
def template_delete_by_id(id: int):
    user = getattr(g, "user", None)
    TemplateService.delete_template_by_id(id, user=user)
    return jsonify({"status": "success", "message": "Template deleted successfully"}), 200


@require_permission()
def template_restore_by_id(id: int):
    user = getattr(g, "user", None)
    template = TemplateService.restore_template_by_id(id, user=user)
    return jsonify(_serialize_template(template)), 200


@require_permission()
def template_create_process_model(id: int):
    """Create a new process model from a template.

    Request body should contain:
    - process_group_id: The process group where the model will be created
    - process_model_id: Optional leaf id; slugified from display_name when omitted
    - display_name: Display name for the new process model
    - description: Optional description for the new process model
    - m8f_tenant_id: Optional explicit tenant for super-admin writes
    """
    user = getattr(g, "user", None)
    body = request.get_json(force=True, silent=True) or {}
    explicit_tenant_id = body.get("m8f_tenant_id") if isinstance(body, dict) else None
    tenant_id = require_catalog_write_tenant_id(
        user,
        explicit_tenant_id=explicit_tenant_id if isinstance(explicit_tenant_id, str) else None,
    )

    process_group_id = body.get("process_group_id")
    process_model_id = body.get("process_model_id")
    display_name = body.get("display_name")
    description = body.get("description")

    if not process_group_id:
        raise ApiError("missing_fields", "process_group_id is required", status_code=400)
    if not display_name:
        raise ApiError("missing_fields", "display_name is required", status_code=400)
    if not process_model_id:
        process_model_id = catalog.slugify_process_model_leaf(str(display_name))
        if not process_model_id:
            raise ApiError(
                "missing_fields",
                "process_model_id is required, or provide a display name to generate one",
                status_code=400,
            )

    # Super-admin workflow writes are permitted only after the selected tenant
    # has been resolved and pinned by the shared tenant-binding helper.
    result = TemplateService.create_process_model_from_template(
        template_id=id,
        process_group_id=process_group_id,
        process_model_id=process_model_id,
        display_name=display_name,
        description=description,
        user=user,
        tenant_id=tenant_id,
    )

    return jsonify(result), 201


@require_permission()
def get_process_model_template_info(modified_process_model_identifier: str):
    """Get the template provenance info for a process model.

    Returns the template info if the process model was created from a template,
    or null if no template info exists for this process model.
    """
    process_model_identifier = modified_process_model_identifier.replace(":", "/")

    tenant_id = getattr(g, "m8flow_tenant_id", None)

    provenance = TemplateService.get_process_model_template_info(
        process_model_identifier=process_model_identifier,
        tenant_id=tenant_id,
    )

    if provenance is None:
        return jsonify(None), 200

    return jsonify(provenance.serialized())
