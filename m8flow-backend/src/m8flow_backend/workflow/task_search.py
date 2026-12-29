# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Read-only Task Review search over the caller's authorized inbox."""

from __future__ import annotations

import os
from datetime import datetime, timezone

from sqlalchemy import and_, case, exists, func, or_, select
from sqlalchemy.orm import contains_eager, joinedload

from m8flow_backend.errors import ApiError
from m8flow_core import api
from m8flow_core.errors import ValidationError
from m8flow_core.models.group import GroupModel
from m8flow_core.models.process_instance import ProcessInstanceModel
from m8flow_core.models.task import TaskModel
from m8flow_core.models.task_definition import TaskDefinitionModel
from m8flow_core.models.user import UserModel
from m8flow_core.models.work_item import WorkItemModel
from m8flow_core.models.work_item_user import WorkItemUserModel

Item = WorkItemModel
Instance = ProcessInstanceModel
Task = TaskModel
Definition = TaskDefinitionModel
# Match WorkItemModel.task_name in core beta 14: the persisted definition ID
# may be qualified for subprocess tasks, while the source BPMN ID is stable.
_TASK_ID = func.coalesce(
    Definition.properties_json["__m8f_task_identifier"].as_string(),
    Definition.bpmn_identifier,
)
_OPEN = and_(Item.completed.is_(False), Instance.status != "suspended")
_COMPLETED = and_(Item.completed.is_(True), Item.task_status == "COMPLETED")
_SORTS = {
    "created_at": Item.created_at,
    "completed_at": case((_COMPLETED, Item.updated_at)),
    "task_title": Definition.bpmn_name,
    "process_model": Instance.process_model_identifier,
    "assignee": select(func.coalesce(UserModel.display_name, UserModel.username))
    .where(UserModel.id == Item.actual_owner_id)
    .scalar_subquery(),
}


def _invalid(field: str, message: str) -> ApiError:
    return ApiError(
        "invalid_task_search", "Invalid task search request", 400, {field: message}
    )


def _date(value: str, field: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is not None and "T" in value:
            return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        raise _invalid(field, "Expected an ISO-8601 timestamp with an offset") from None
    raise _invalid(field, "Expected an ISO-8601 timestamp with an offset")


def _search_source(tenant_id: str, candidate_id: int | None, include_candidates: bool):
    statement = (
        select(Item)
        .join(
            Instance,
            and_(
                Instance.id == Item.process_instance_id,
                Instance.m8f_tenant_id == Item.m8f_tenant_id,
            ),
        )
        .outerjoin(
            Task,
            and_(
                Task.guid == Item.task_guid,
                Task.m8f_tenant_id == Item.m8f_tenant_id,
            ),
        )
        .outerjoin(
            Definition,
            and_(
                Definition.id == Task.task_definition_id,
                Definition.m8f_tenant_id == Task.m8f_tenant_id,
            ),
        )
        .where(Item.m8f_tenant_id == tenant_id)
    )
    if candidate_id is not None:
        visibility = Item.actual_owner_id == candidate_id
        if include_candidates:
            visibility = or_(visibility, exists().where(
                WorkItemUserModel.m8f_tenant_id == Item.m8f_tenant_id,
                WorkItemUserModel.work_item_id == Item.id,
                WorkItemUserModel.user_id == candidate_id,
            ))
        statement = statement.where(visibility)
    return statement


def _apply_filters(statement, filters: dict, actor_id: int, path: str = "filters"):
    state = filters.get("state", "open")
    statement = statement.where(
        {"open": _OPEN, "completed": _COMPLETED, "all": or_(_OPEN, _COMPLETED)}[state]
    )
    for name, column in (
        ("process_model_identifiers", Instance.process_model_identifier),
        ("task_identifiers", _TASK_ID),
        ("lane_group_ids", Item.lane_assignment_id),
    ):
        if name in filters:
            statement = statement.where(column.in_(filters[name]))
    if "businessKey" in filters:
        statement = statement.where(Instance.business_key == filters["businessKey"].strip())
    if title := filters.get("task_title_contains"):
        statement = statement.where(
            Definition.bpmn_name.icontains(title, autoescape=True)
        )
    if assignee := filters.get("assignee"):
        if assignee == "unassigned":
            statement = statement.where(Item.actual_owner_id.is_(None))
        else:
            statement = statement.where(
                Item.actual_owner_id == (actor_id if assignee == "me" else assignee)
            )
    if completer := filters.get("completed_by_user_id"):
        statement = statement.where(_COMPLETED, Item.completed_by_user_id == completer)
    for prefix, column in (
        ("created", Item.created_at),
        ("completed", Item.updated_at),
    ):
        start, end = (f"{prefix}_{suffix}" for suffix in ("from", "to"))
        lower = _date(filters[start], f"{path}.{start}") if start in filters else None
        upper = _date(filters[end], f"{path}.{end}") if end in filters else None
        if lower is not None and upper is not None and lower >= upper:
            raise _invalid(
                f"{path}.{end}", "The upper bound must be after the lower bound"
            )
        if lower is not None:
            statement = statement.where(column >= lower)
        if upper is not None:
            statement = statement.where(column < upper)
        if prefix == "completed" and (lower is not None or upper is not None):
            statement = statement.where(_COMPLETED)
    return statement


def _fields(session, index, statement, tenant_id: str) -> list[dict]:
    authorized_tasks = statement.with_only_columns(
        Instance.bpmn_process_definition_id,
        Instance.process_model_identifier,
        _TASK_ID,
        maintain_column_froms=True,
    ).distinct()
    return index.list_fields(
        session, tenant_id=tenant_id, authorized_tasks=authorized_tasks
    )


def _options(session, statement) -> dict:
    axes = (
        (
            "process_models",
            Instance.process_model_identifier,
            Instance.process_model_display_name,
        ),
        ("tasks", _TASK_ID, Definition.bpmn_name),
        ("lane_groups", Item.lane_assignment_id, GroupModel.name),
    )
    options = {}
    for name, key, label in axes:
        query = statement
        if name == "lane_groups":
            query = query.join(GroupModel, GroupModel.id == Item.lane_assignment_id)
        columns = (
            (key, label, Instance.process_model_identifier)
            if name == "tasks"
            else (key, label)
        )
        rows = session.execute(
            query.with_only_columns(*columns, maintain_column_froms=True)
            .where(key.is_not(None))
            .distinct()
            .order_by(key, label)
        )
        options[name] = [
            {
                "id": row[0],
                "label": row[1] or str(row[0]),
                **({"process_model": row[2]} if name == "tasks" else {}),
            }
            for row in rows
        ]
    return options


def _variable_search(tenant_id: str):
    """Return the core index and whether this tenant may use variable search."""
    index = getattr(api, "task_variable_search", None)
    enabled = index is not None and tenant_id in {
        value.strip()
        for value in os.getenv("M8FLOW_TASK_VARIABLE_SEARCH_TENANTS", "").split(",")
    }
    return index, enabled


def _unavailable() -> ApiError:
    return ApiError(
        "task_variable_search_unavailable",
        "Variable search is unavailable for this tenant",
        503,
    )


def _validate(index, fields: list[dict], items: list, path: str, *, predicate: bool):
    for i, item in enumerate(items):
        try:
            index.validate_search_field(item, fields, predicate=predicate)
        except ValidationError as exc:
            raise _invalid(path if path == "sort" else f"{path}.{i}", str(exc)) from exc


def _count(session, statement) -> int:
    return int(
        session.scalar(
            statement.with_only_columns(func.count(), maintain_column_froms=True)
        )
        or 0
    )


def search_tasks(
    session, *, tenant_id: str, candidate_id: int | None, actor_id: int,
    include_candidates: bool, body: dict,
):
    """Return a page, total and options inside the same authorized task scope."""
    source = _search_source(tenant_id, candidate_id, include_candidates)
    filters = body.get("filters", {})
    statement = _apply_filters(source, filters, actor_id)
    sort = body.get("sort", {"by": "created_at", "dir": "desc"})
    by = sort["by"]
    predicates = body.get("variables", [])
    columns = body.get("columns", [])
    variable_sort = by == "variable"
    include_options = body.get("include_filter_options", False)
    index, enabled = _variable_search(tenant_id)
    if not enabled and (predicates or columns or variable_sort):
        raise _unavailable()
    fields = []
    if enabled and (include_options or predicates or columns or variable_sort):
        fields = _fields(
            session, index, source.where(or_(_OPEN, _COMPLETED)), tenant_id
        )
    if enabled:
        _validate(index, fields, predicates, "variables", predicate=True)
        _validate(index, fields, columns, "columns", predicate=False)
        _validate(index, fields, [sort] if variable_sort else [], "sort", predicate=False)
    if predicates:
        statement = statement.where(*index.conditions(predicates))
    total = _count(session, statement)
    order = index.sort_value(sort) if variable_sort else _SORTS[by]
    ascending = sort.get("dir", "desc") == "asc"
    order_by = (
        (order.asc(), Item.id.asc()) if ascending else (order.desc(), Item.id.desc())
    )
    page, per_page = body.get("page", 1), body.get("per_page", 20)
    rows = list(
        session.scalars(
            statement.options(
                contains_eager(Item.process_instance),
                contains_eager(Item.task_model).contains_eager(Task.task_definition),
                joinedload(Item.completed_by_user),
                joinedload(Item.actual_owner),
                joinedload(Item.lane_assignment),
            )
            .order_by(order_by[0].nulls_last(), order_by[1])
            .limit(per_page)
            .offset((page - 1) * per_page)
        )
    )
    variable_values = (
        index.load_columns(session, tenant_id=tenant_id, tasks=rows, columns=columns)
        if columns
        else {}
    )
    options = None
    if include_options:
        options = _options(
            session,
            _apply_filters(source, {"state": filters.get("state", "open")}, actor_id),
        )
        options.update(variables=fields, variables_available=enabled)
    return rows, total, variable_values, options


def count_tasks(
    session, *, tenant_id: str, candidate_id: int | None, actor_id: int,
    include_candidates: bool, queries: list,
) -> list[dict]:
    """Count each query in the caller's authorized scope, in request order."""
    source = _search_source(tenant_id, candidate_id, include_candidates)
    index, enabled = _variable_search(tenant_id)
    fields = None
    counts = []
    for i, query in enumerate(queries):
        path = f"queries.{i}"
        statement = _apply_filters(
            source, query.get("filters", {}), actor_id, f"{path}.filters"
        )
        if predicates := query.get("variables", []):
            if not enabled:
                raise _unavailable()
            if fields is None:
                fields = _fields(
                    session, index, source.where(or_(_OPEN, _COMPLETED)), tenant_id
                )
            _validate(index, fields, predicates, f"{path}.variables", predicate=True)
            statement = statement.where(*index.conditions(predicates))
        counts.append({"id": query["id"], "count": _count(session, statement)})
    return counts
