# Share decision tables between processes

Keep a decision table in one place and call it from any process model in the
tenant. The DMN library stores the shared DMN files and every version you
publish.

## Prerequisites

- To create, edit, publish, restore, or delete a shared DMN: the `editor` or
  `tenant-admin` role. A `viewer` can open the library but not change it.
- Each DMN holds one or more plain decision tables. The library rejects a DMN
  whose decisions depend on each other when you publish it.

## Publish a shared DMN

1. In the sidebar, under **Setup**, select **DMN library**, then **New DMN**.
2. Enter a **Name** and a **Key**. The key identifies the DMN in process models,
   so you can't change it later. To start from a file you already have, select
   it under **Start from a DMN file**.
3. Edit the table, then select **Save**. This changes only the draft.
4. Select **Publish**. The first publish creates version 1, the next one
   version 2, and so on. A published version never changes.

## Call it from a process

1. In the process modeler, select a business rule task.
2. Under **Select Decision Table**, choose an entry that starts with
   **Library:**. Only published decisions are listed.
3. Under **Library version**, choose **Latest** or a version number.
4. Save and publish the process model.

Publishing the process model saves a copy of the DMN version it uses. The
process runs that copy, however it starts and also when another process calls
it.

| Library version | What a publish uses |
|---|---|
| **Latest** | The newest library version at that moment |
| A number, for example **Version 1** | That version, every time |

## Use a newer version

A new library version doesn't change any process by itself. Running instances
and published process models keep the copy they have.

Process models set to **Latest** show **Library update available** when a newer
version exists. Publish the process model again to use it. For a process model
set to a number, change the number, then save and publish.

If you restore an old version of a process model that uses **Latest**, the next
publish takes the newest library version, not the one that was current then.

## Go back to an old version

1. Open the DMN and select **Version History**.
2. Select **View** to read a version, or **Restore to Draft** to copy it into
   the draft.
3. Publish the draft. It becomes a new version.

## Delete a shared DMN

Select **Used by** to see the process models that use the DMN, in their draft or
in their published version. You can delete the DMN only when that list is empty.

Old versions of process models don't block a delete. If you restore one that
uses a deleted DMN, its next publish fails with a message that names the DMN.

## Limits

- A process can't use another tenant's library.
- The template editor doesn't list library decisions. A template made from a
  process model keeps its references, and a model created from it looks them up
  in its own tenant's library when it is published.
