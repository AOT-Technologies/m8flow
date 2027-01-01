# SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
#
# SPDX-License-Identifier: Apache-2.0

"""Model-local DMN decisions: several DMN files and decisions per process model.

Today a release hands core one DMN document, chosen by ``catalog.select_dmn_xml``,
and only the first decision of that document is registered. That is enough for
almost every model, and those models keep exactly that path.

When it isn't enough (a Business Rule Task calls a decision that isn't the first
decision of the selected file), and the installed m8flow-core supports it,
the release instead gets *decision sources*: every called decision, each with
the DMN file that defines it. They are passed to core when the release is
imported, and supplied again by :func:`resolve_decision_sources` whenever core
builds a workflow from the release (starts, timers, signals, call activities).

Nothing is stored. Results are cached by release *and content*: a publish that
fails is rolled back, and the next publish reuses its release number with
different files, so the release number alone would serve stale sources.
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from hashlib import sha256
from typing import Any

from m8flow_core import api

from m8flow_backend.catalog import dmn_references
from m8flow_backend.catalog.dmn_decisions import (
    called_decision_ids,
    decision_ids,
    decision_summaries,
)
from m8flow_backend.errors import ApiError

LOGGER = logging.getLogger(__name__)

RELEASE_VERSION_CONTROL_TYPE = "m8flow_release"
_CACHE_SIZE = 512
_cache: OrderedDict[tuple[str, str, str, str], dict[str, Any] | None] = OrderedDict()
_cache_lock = threading.Lock()


class DecisionSourceError(ValueError):
    """The model's DMN files can't supply a called decision unambiguously."""


def supported() -> bool:
    """Whether the installed m8flow-core accepts decision sources."""
    return hasattr(api, "set_default_decision_source_resolver") and hasattr(
        api, "DecisionSource"
    )


def install_resolver_at_boot() -> bool:
    """Install the core resolver for this process when core supports it.

    Called from every process that builds workflows: the Flask app (also used
    by the NATS trigger consumer) and the Celery worker. There is no switch:
    models that today's single-DMN path covers never reach the resolver's
    sources, so installing it changes nothing for them.
    """
    if not supported():
        LOGGER.info(
            "The installed m8flow-core does not support decision sources; "
            "models keep the single-DMN path"
        )
        return False
    # getattr, not api.<name>: the pinned core may predate decision sources
    # (supported() above), same as the other newer-core features the host uses.
    install = getattr(api, "set_default_decision_source_resolver")
    install(resolve_decision_sources)
    return True


def release_dmn_files(contents: dict[str, Any]) -> dict[str, str]:
    from m8flow_backend.catalog import versioned, versions

    return {
        name: versioned.decode_xml(versions.read_file(contents, name), "DMN")
        for name in sorted(contents["files"])
        if name.lower().endswith(".dmn")
    }


def model_decision_sources(
    dmn_files: dict[str, str],
    bpmn_xml: str,
    *,
    new_publish: bool = False,
    library: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    """Decision sources for ``bpmn_xml``, or ``None`` when today's path covers it.

    Today's path covers a BPMN when every decision it calls is the only
    decision of the file ``select_dmn_xml`` picks. Which file that is, that
    function decides; its logic is never repeated here, so the two can't
    disagree. A file with several decisions always needs sources: SpiffWorkflow's
    own DMN parser can't read it, even when only its first decision is called.

    A release that was already published may call a decision that is in none
    of its own DMN files: before decision sources, a parent and its
    call-activity children shared one parser, so either could use the other's
    decision. Such a release keeps today's path when the decisions it does
    find are covered by it. ``new_publish`` drops that allowance, so a new
    publish must define every called decision in its own DMN files.

    ``library`` holds the library documents saved in the release. A BPMN that
    calls a library decision always needs sources.
    """
    from m8flow_backend import catalog

    called = called_decision_ids(bpmn_xml)
    if not called:
        return None
    from_library = {text for text in called if text.startswith(dmn_references.PREFIX)}
    if not dmn_files and not from_library:
        # No DMN at all: core's no-op engine path, exactly as with the flag off.
        # Sources here would turn releases published before the flag into hard
        # failures at start and during tenant-wide signal sync.
        return None
    files_by_decision: dict[str, list[str]] = {}
    for name in sorted(dmn_files):
        for decision_id in dict.fromkeys(decision_ids(dmn_files[name])):
            files_by_decision.setdefault(decision_id, []).append(name)
    covered = called if new_publish or from_library else called & files_by_decision.keys()
    selected = catalog.select_dmn_xml(dmn_files, bpmn_xml)
    if (
        selected is not None
        and len(decision_ids(selected)) == 1
        and covered <= {catalog._dmn_decision_id(selected)}
    ):
        return None
    decision_source = getattr(api, "DecisionSource")  # pinned core may predate it
    sources: dict[str, Any] = {}
    for decision_id in sorted(called):
        names = files_by_decision.get(decision_id, [])
        if len(names) > 1:
            raise DecisionSourceError(
                f"Decision {decision_id!r} is defined in more than one DMN file: "
                f"{', '.join(names)}"
            )
        if names:
            sources[decision_id] = decision_source(
                decision_id, dmn_files[names[0]], file_name=names[0], origin="model"
            )
        # A called decision with no file is left out: core reports it by name.
    for text in sorted(from_library):
        reference = dmn_references.parse(text)
        document = reference and dmn_references.document_for(reference, library or {})
        if document:  # else left out too, for a model that was never published
            sources[text] = decision_source(
                text,
                document,
                file_name=f"{reference.key}.dmn",
                origin="library",
                scope_key=reference.key,
                library_version=reference.version,
            )
    return sources


def reject_duplicate_called_decisions(dmn_files: dict[str, str], bpmn_xml: str) -> None:
    """Publish check: each called decision is defined once across the model's DMN files.

    :func:`model_decision_sources` returns early for models today's path covers,
    and that path silently uses the first match. Checked at publish only, so a
    release published before this check still starts.
    """
    for decision_id in sorted(called_decision_ids(bpmn_xml)):
        names = [
            name
            for name in sorted(dmn_files)
            for found in decision_ids(dmn_files[name])
            if found == decision_id
        ]
        files = list(dict.fromkeys(names))
        if len(files) > 1:
            raise DecisionSourceError(
                f"Decision {decision_id!r} is defined in more than one DMN file: "
                f"{', '.join(files)}"
            )
        if len(names) > 1:
            raise DecisionSourceError(
                f"Decision {decision_id!r} is defined more than once in {files[0]}"
            )


def disk_model_needs_decision_sources(tenant_id: str, model_id: str) -> bool:
    """Whether a model that exists only on disk needs decision sources to start.

    Such a model starts with one DMN file and no sources, and the resolver only
    serves releases. Start imports it into versioned state instead (see
    ``workflow.start``), so it runs as a release. A model whose decisions are
    ambiguous also counts: its release then fails with the publish message.
    """
    if not supported():
        return False
    from m8flow_backend.catalog import versioned, versions

    legacy = versions.legacy_model(tenant_id, model_id)
    if legacy is None:
        return False
    _meta, contents = legacy
    primary = versions.primary_bpmn(contents, model_id)
    if primary is None:
        return False
    try:
        bpmn_xml = versioned.bpmn_xml(contents, primary)
        return model_decision_sources(release_dmn_files(contents), bpmn_xml) is not None
    except DecisionSourceError:
        return True
    except ApiError:
        return False  # unreadable files: today's path reports them as before


def _cache_key(
    tenant_id: str,
    model_id: str,
    reference: str,
    bpmn_xml: str,
    dmn_files: dict[str, str],
    library: dict[str, str],
    *,
    new_publish: bool = False,
) -> tuple[str, str, str, str, bool]:
    digest = sha256(bpmn_xml.encode("utf-8"))
    # A library document is named key@version, which no DMN file can be.
    for name, text in sorted({**dmn_files, **library}.items()):
        digest.update(b"\0" + name.encode("utf-8") + b"\0" + text.encode("utf-8"))
    return (tenant_id, model_id, reference, digest.hexdigest(), new_publish)


def _cached(key, compute):
    with _cache_lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    value = compute()
    with _cache_lock:
        _cache[key] = value
        _cache.move_to_end(key)
        while len(_cache) > _CACHE_SIZE:
            _cache.popitem(last=False)
    return value


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


def release_decision_sources(
    entry: Any, bpmn_xml: str, *, new_publish: bool = False
) -> dict[str, Any] | None:
    """Sources for one BPMN file of a release; ``None`` keeps today's path."""
    if not supported():
        return None
    from m8flow_backend.catalog import versions

    dmn_files = release_dmn_files(entry.contents)
    library = entry.contents.get(dmn_references.CONTENTS_KEY, {})
    key = _cache_key(
        entry.m8f_tenant_id,
        entry.model_id,
        versions.definition_reference(entry),
        bpmn_xml,
        dmn_files,
        library,
        new_publish=new_publish,
    )
    return _cached(
        key,
        lambda: model_decision_sources(
            dmn_files, bpmn_xml, new_publish=new_publish, library=library
        ),
    )


def publish_decision_sources(
    entry: Any, bpmn_xml: str, *, new_publish: bool = False
) -> dict[str, Any] | None:
    """Like :func:`release_decision_sources`, with errors shaped for publish.

    ``new_publish`` also rejects a called decision that is defined more than
    once or in none of the model's DMN files. Bootstrap and resume deploy
    releases that were already published, so they leave it off.
    """
    try:
        if new_publish and supported():
            reject_duplicate_called_decisions(release_dmn_files(entry.contents), bpmn_xml)
        return release_decision_sources(entry, bpmn_xml, new_publish=new_publish)
    except DecisionSourceError as exc:
        raise ApiError(
            "invalid_process_model",
            f"This process model cannot be published: {exc}",
            422,
        ) from exc


def resolve_decision_sources(context: Any) -> dict[str, Any] | None:
    """Core resolver: sources for a definition imported from a release."""
    if (
        context.bpmn_version_control_type != RELEASE_VERSION_CONTROL_TYPE
        or not context.bpmn_version_control_identifier
        or not context.process_model_identifier
        or not context.called_decision_ids
        or not context.bpmn_xml
    ):
        return None
    from m8flow_backend.catalog import versions

    session = context.session or versions.request_session()
    if session is None:
        raise DecisionSourceError("No database session to read the release")
    entry = versions.release_by_reference(
        session,
        context.tenant_id,
        context.process_model_identifier,
        context.bpmn_version_control_identifier,
    )
    if entry is None:
        # Not cached: the release may simply not be visible in this session yet.
        return None
    dmn_files = release_dmn_files(entry.contents)
    library = entry.contents.get(dmn_references.CONTENTS_KEY, {})
    key = _cache_key(
        context.tenant_id,
        context.process_model_identifier,
        context.bpmn_version_control_identifier,
        context.bpmn_xml,
        dmn_files,
        library,
    )
    return _cached(
        key, lambda: model_decision_sources(dmn_files, context.bpmn_xml, library=library)
    )


__all__ = [
    "DecisionSourceError",
    "clear_cache",
    "decision_ids",
    "decision_summaries",
    "disk_model_needs_decision_sources",
    "install_resolver_at_boot",
    "model_decision_sources",
    "publish_decision_sources",
    "release_decision_sources",
    "reject_duplicate_called_decisions",
    "release_dmn_files",
    "resolve_decision_sources",
    "supported",
]
