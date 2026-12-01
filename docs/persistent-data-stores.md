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

The existing process/model permissions authorize workflow execution; this
feature adds no store administration endpoint or separate permission bypass.
PostgreSQL RLS and explicit tenant predicates protect the persistence table.

## Installation and release dependency

Apply the forward `persistent_data_stores` host migration and use the coordinated
core build exposing `DataStoreProvider` and `set_default_data_store_provider_factory`.
The host registers its provider during application startup. Model validation
performs no database reads or writes and rejects unresolved references on save
and upload.

The current committed dependency remains `m8flow-core==1.1.0b2` until the new core
API is published. That release does not contain this hook: the host rejects
Data Store saves with an upgrade message under that dependency. Before shipping
this feature, publish the coordinated core change, then update the host's exact
PyPI pin and regenerate `uv.lock`. Do not commit a local source/wheel dependency
or claim the old pin supplies the feature.

Downgrading the host migration drops the Data Store table and its documents;
back up those documents before downgrade. Older core builds cannot restore
instances containing the new Data Store specification.
