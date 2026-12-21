# Persistent BPMN Data Stores

Data Stores hold one JSON document per `(tenant ID, store key)`. They are shared
by every process model using the same key in that tenant. Another tenant using
the identical key gets a separate document. An unwritten store reads as `{}`.

In the designer, create a Data Store reference from the palette or replacement
menu. In **Persistent Data Store**, enter a new key or select a declaration in
the current diagram. Connect a data input association from the reference to a
script task and an output association back to the reference.

The declaration's BPMN ID is the key and the Python variable. For a declaration
`<dataStore id="ds" name="Shared counter"/>`, this script increments its document:

```python
ds = {"count": ds.get("count", 0) + 1}
```

The label and the reference shape's ID do not affect persistence. Keys use
1–255 ASCII characters: a letter or underscore first, followed by letters,
digits, underscores, dots or hyphens. A changed key selects a different store.
Deleting a reference, model or instance leaves the shared document intact.

The executable fixture is
[persistent_data_store.bpmn](../m8flow-backend/tests/fixtures/persistent_data_store.bpmn).
Two committed instances produce `{"count": 2}`. Input-only associations read
without writing; output-only associations replace the document after observing
its revision before the task runs. Values must be strictly JSON-compatible:
no Python objects, tuples, non-string object keys, NaN, or infinity.

## Transactions and conflicts

Writes use the workflow's SQLAlchemy session and commit or roll back with its
transaction. All persistent outputs from one task are written under one
savepoint. A stale revision returns `data_store_conflict` (HTTP 409); it never
silently overwrites another instance. There is no automatic retry. In embedded
core use, a caller that commits the error state can explicitly invoke
`RetryProcessInstanceCommand`; the failed task reloads the current document
before rerunning. A caller rollback undoes both workflow and store changes.

## Inspecting and correcting documents

Use an authorized workflow with an input-only association to read the document
and expose it through an access-controlled workflow step. To correct it, use a
script task with both input and output associations. Read the current document
and apply the correction in that task so the write uses the revision it read.
Direct database edits bypass the provider's revision checks.

Existing workflow permissions govern these operations. PostgreSQL RLS and
explicit tenant predicates protect the persistence table. A tenant-scoped page
for finding, viewing, and correcting documents is tracked in
[M8F-802](https://aottech.atlassian.net/browse/M8F-802).

## Installation and release dependency

Apply the host migrations through `catalog_managed_signal_starts` before starting
the backend or workers. The host uses the published `m8flow-core==1.1.0b12` package and registers its
Data Store provider during startup. Model validation rejects unresolved
references on save and upload without reading or writing stored documents.

The [beta 7 rollback](how-to/upgrade.md#upgrade-to-m8flow-core-110b9) preserves
Data Store documents. Downgrading through `persistent_data_stores` drops the
table and its documents. Back them up before moving past that revision. Core
builds that predate Data Store support cannot restore instances using it.

## Legacy Spiff tables

The host and pinned core do not create or use `json_data_store`,
`kkv_data_store`, or `kkv_data_store_entry`. Older databases may still contain
these tables and data. The `persistent_data_stores` migration leaves them
intact. Legacy process-group identities and KKV entries require an explicit
mapping to tenant IDs, store keys, and JSON documents. Before migrating or
removing legacy tables, use a read-only inventory to establish which tables
and rows exist in each affected database and agree on that mapping.
