// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import * as React from "react"
import type { Meta, StoryObj } from "@storybook/react-vite"
import { MemoryRouter } from "react-router-dom"

import { DataTable, type DataTableColumn } from "@/components/library/data-table/DataTable"
import { Pagination } from "@/components/library/pagination/Pagination"
import { Card } from "@/components/ui/card"
import { ListScrollArea } from "./ListScrollArea"

interface Row {
  id: number
  name: string
  owner: string
}

const rows: Row[] = Array.from({ length: 25 }, (_, i) => ({ id: i + 1, name: `Record ${i + 1}`, owner: "Priya Shah" }))
const columns: DataTableColumn<Row>[] = [
  { key: "id", header: "#", width: "80px" },
  { key: "name", header: "Name" },
  { key: "owner", header: "Owner" },
]

const meta = {
  title: "Library/ListScrollArea",
  component: ListScrollArea,
  args: { ready: true, children: null },
  decorators: [
    (Story) => (
      <MemoryRouter>
        <Story />
      </MemoryRouter>
    ),
  ],
} satisfies Meta<typeof ListScrollArea>

export default meta
type Story = StoryObj<typeof meta>

/** The list-page layout: title and filters stay put, rows scroll under pinned headings, pagination stays at the bottom. */
export const ListPage: Story = {
  render: (args) => {
    const [page, setPage] = React.useState(1)
    return (
      <div className="flex h-[560px] flex-col p-6">
        <h1 className="mb-4 font-display text-2xl font-semibold">Records</h1>
        <div className="mb-4 text-sm text-muted-foreground">Search and filters</div>
        <Card variant="bordered" className="min-h-80 flex-1">
          <ListScrollArea ready={args.ready}>
            <DataTable columns={columns} rows={rows} getRowKey={(row) => row.id} className="overflow-visible" />
          </ListScrollArea>
          <div className="border-t border-border px-[22px] py-3.5">
            <Pagination page={page} onPageChange={setPage} totalItems={60} pageSize={25} pageSizeOptions={[25, 50, 100]} onPageSizeChange={() => {}} />
          </div>
        </Card>
      </div>
    )
  },
}
