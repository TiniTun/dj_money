import { useState } from 'react'
import { type ReviewTab, type useReview, chooseCategory, confirmCategories } from '@/api/queries'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { ReviewCard } from './ReviewCard'

type ReviewListProps = {
  tab: ReviewTab
  query: ReturnType<typeof useReview>
  // Expenses that have left this tab -> how many of its pages were loaded at that moment
  done: ReadonlyMap<number, number>
  left: number
  // `updated`: other expenses can get the category too, all of them from the queue
  onChosen: (id: number, updated: number[]) => void
  onConfirmed: (ids: number[]) => void
}

export function ReviewList({ tab, query, done, left, onChosen, onConfirmed }: ReviewListProps) {
  const { data, isError, hasNextPage, isFetchingNextPage, isFetchNextPageError, fetchNextPage } = query
  const [busy, setBusy] = useState<ReadonlySet<number>>(new Set())
  const [isConfirming, setIsConfirming] = useState(false)
  const [confirmFailed, setConfirmFailed] = useState(false)

  if (!data) {
    if (!isError) return <Skeleton className="h-48" />
    return (
      <Alert variant="destructive">
        <AlertDescription>Не удалось загрузить очередь. Попробуйте обновить страницу.</AlertDescription>
      </Alert>
    )
  }

  const items = data.pages.flatMap((page, pageIndex) => page.items.map((item) => ({ ...item, pageIndex })))
  // The counts come from the server with each page, so only later choices are subtracted from them.
  const samePlace = (item: (typeof items)[number]) =>
    item.same_place -
    items.filter(
      (other) =>
        other.id !== item.id &&
        other.title.toLowerCase() === item.title.toLowerCase() &&
        (done.get(other.id) ?? 0) > item.pageIndex,
    ).length
  const toConfirm = items.filter((item) => !done.has(item.id) && !busy.has(item.id)).map((item) => item.id)

  function changeBusy(id: number, isBusy: boolean) {
    setBusy((before) => {
      const after = new Set(before)
      if (isBusy) after.add(id)
      else after.delete(id)
      return after
    })
  }

  async function confirmAll() {
    setIsConfirming(true)
    setConfirmFailed(false)
    try {
      await confirmCategories(toConfirm)
      // Also those that the server skipped: they have been decided about elsewhere
      onConfirmed(toConfirm)
    } catch {
      setConfirmFailed(true)
    }
    setIsConfirming(false)
  }

  return (
    <>
      {left === 0 && (
        <p className="text-sm text-muted-foreground">{tab === 'pending' ? 'Всё разобрано' : 'Всё проверено'}</p>
      )}
      {tab === 'applied' && toConfirm.length > 0 && (
        <Button size="lg" className="self-start" disabled={isConfirming} onClick={confirmAll}>
          {`Всё верно (${toConfirm.length})`}
        </Button>
      )}
      {confirmFailed && (
        <Alert variant="destructive">
          <AlertDescription>Не удалось сохранить. Попробуйте ещё раз.</AlertDescription>
        </Alert>
      )}
      <ul className="flex flex-col gap-3">
        {items.map((item) => (
          <ReviewCard
            key={item.id}
            item={item}
            samePlace={samePlace(item)}
            done={done.has(item.id)}
            onChoose={async (categoryId, remember) =>
              onChosen(item.id, await chooseCategory(item.id, categoryId, remember))
            }
            onBusyChange={(isBusy) => changeBusy(item.id, isBusy)}
          />
        ))}
      </ul>
      {isFetchNextPageError && (
        <Alert variant="destructive">
          <AlertDescription>Не удалось загрузить продолжение</AlertDescription>
        </Alert>
      )}
      {hasNextPage && left > 0 && (
        <Button variant="outline" size="lg" disabled={isFetchingNextPage} onClick={() => fetchNextPage()}>
          Показать ещё
        </Button>
      )}
    </>
  )
}
