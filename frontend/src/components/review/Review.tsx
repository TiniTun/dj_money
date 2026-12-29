import { useState } from 'react'
import { type ReviewTab, useMe, useReview } from '@/api/queries'
import { Button } from '@/components/ui/button'
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group'
import { ReviewList } from './ReviewList'

const TABS: { tab: ReviewTab; name: string }[] = [
  { tab: 'pending', name: 'Разобрать' },
  { tab: 'applied', name: 'Проверить за Claude' },
]

// Expenses without a category and the categories from Claude that the owner has not checked yet.
export function Review() {
  useMe() // sets the CSRF cookie that saving needs
  const [selected, setSelected] = useState<ReviewTab>('pending')
  const queries = { pending: useReview('pending'), applied: useReview('applied') }
  // Expenses that have left a tab -> how many of its pages were loaded at that moment
  const [done, setDone] = useState<Record<ReviewTab, ReadonlyMap<number, number>>>({
    pending: new Map(),
    applied: new Map(),
  })

  function leave(tab: ReviewTab, ids: number[]) {
    const loadedPages = queries[tab].data?.pages.length ?? 0
    setDone((before) => {
      const after = new Map(before[tab])
      for (const id of ids) {
        if (!after.has(id)) after.set(id, loadedPages)
      }
      return { ...before, [tab]: after }
    })
  }

  const left = (tab: ReviewTab) => {
    const pages = queries[tab].data?.pages
    return pages ? Math.max(0, pages[0].totals[tab] - done[tab].size) : undefined
  }

  return (
    <div className="mx-auto max-w-2xl p-4">
      <header className="flex items-center justify-between gap-4">
        <h1 className="text-xl font-semibold">Категории</h1>
        <Button asChild variant="ghost">
          <a href="/">На главную</a>
        </Button>
      </header>
      <ToggleGroup
        type="single"
        variant="outline"
        className="mt-4"
        aria-label="Что показать"
        value={selected}
        // Clicking the selected item gives an empty value: ignore it, one tab is always chosen.
        onValueChange={(value) => {
          if (value === 'pending' || value === 'applied') setSelected(value)
        }}
      >
        {TABS.map(({ tab, name }) => (
          <ToggleGroupItem key={tab} value={tab}>
            {left(tab) === undefined ? name : `${name} · ${left(tab)}`}
          </ToggleGroupItem>
        ))}
      </ToggleGroup>
      {TABS.map(({ tab }) => (
        // The other tab is only hidden: removing its cards would cancel choices that are not sent yet
        <main key={tab} hidden={tab !== selected} className="mt-4">
          <div className="flex flex-col gap-3">
            <ReviewList
              tab={tab}
              query={queries[tab]}
              done={done[tab]}
              left={left(tab) ?? 0}
              onChosen={(id, updated) => {
                leave(tab, [id])
                leave(
                  'pending',
                  updated.filter((other) => other !== id),
                )
              }}
              onConfirmed={(ids) => leave('applied', ids)}
            />
          </div>
        </main>
      ))}
    </div>
  )
}
