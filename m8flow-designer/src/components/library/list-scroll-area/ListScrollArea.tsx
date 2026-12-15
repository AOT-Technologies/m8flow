// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import * as React from "react"
import { ArrowUp } from "lucide-react"
import { useTranslation } from "react-i18next"

import { Button } from "@/components/ui/button"
import { useRestoreScroll } from "@/lib/listState"
import { cn } from "@/lib/utils"

/** Scroll distance (px) after which the "Back to top" button appears. */
const BACK_TO_TOP_AFTER = 300

export interface ListScrollAreaProps {
  /** Restore the remembered scroll offset once the list has loaded. */
  ready: boolean
  children: React.ReactNode
  className?: string
}

/**
 * The scrolling region of a list page whose header, filters and pagination stay put.
 * Fills the remaining height of a flex-column parent and scrolls on both axes, so a
 * `DataTable` inside it (given `className="overflow-visible"`) keeps its column
 * headings pinned while the rows scroll underneath.
 */
function ListScrollArea({ ready, children, className }: ListScrollAreaProps) {
  const { t } = useTranslation()
  const ref = React.useRef<HTMLDivElement>(null)
  const [showBackToTop, setShowBackToTop] = React.useState(false)
  useRestoreScroll(ready, ref)

  return (
    <div className={cn("relative flex min-h-64 flex-1 flex-col", className)}>
      <div
        ref={ref}
        data-slot="list-scroll-area"
        className="min-h-0 flex-1 overflow-auto"
        onScroll={(event) => setShowBackToTop(event.currentTarget.scrollTop > BACK_TO_TOP_AFTER)}
      >
        {children}
      </div>
      {showBackToTop ? (
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="absolute right-4 bottom-4 z-20 shadow-md"
          onClick={() => ref.current?.scrollTo({ top: 0, behavior: "smooth" })}
        >
          <ArrowUp aria-hidden />
          {t("common.backToTop")}
        </Button>
      ) : null}
    </div>
  )
}

export { ListScrollArea }
