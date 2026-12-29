import { useState } from 'react'
import { chooseCategory, useMe, useReview } from '@/api/queries'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { ReviewCard } from './ReviewCard'

// The queue of expenses without a category.
export function Review() {
  useMe() // sets the CSRF cookie that saving needs
  const { data, isError, hasNextPage, isFetchingNextPage, isFetchNextPageError, fetchNextPage } = useReview()
  // Expenses that got a category here -> how many pages were loaded at that moment
  const [done, setDone] = useState<ReadonlyMap<number, number>>(new Map())

  async function choose(id: number, categoryId: number, remember: boolean) {
    const updated = await chooseCategory(id, categoryId, remember)
    setDone((before) => {
      const after = new Map(before)
      for (const expense of updated) {
        if (!after.has(expense)) after.set(expense, data?.pages.length ?? 0)
      }
      return after
    })
  }

  let content
  if (data) {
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
    const left = Math.max(0, data.pages[0].total - done.size)
    content = (
      <>
        <p className="text-sm text-muted-foreground">{left > 0 ? `В очереди: ${left}` : 'Всё разобрано'}</p>
        <ul className="flex flex-col gap-3">
          {items.map((item) => (
            <ReviewCard
              key={item.id}
              item={item}
              samePlace={samePlace(item)}
              done={done.has(item.id)}
              onChoose={(categoryId, remember) => choose(item.id, categoryId, remember)}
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
  } else if (isError) {
    content = (
      <Alert variant="destructive">
        <AlertDescription>Не удалось загрузить очередь. Попробуйте обновить страницу.</AlertDescription>
      </Alert>
    )
  } else {
    content = <Skeleton className="h-48" />
  }

  return (
    <div className="mx-auto max-w-2xl p-4">
      <header className="flex items-center justify-between gap-4">
        <h1 className="text-xl font-semibold">Разобрать</h1>
        <Button asChild variant="ghost">
          <a href="/">На главную</a>
        </Button>
      </header>
      <main className="mt-4 flex flex-col gap-3">{content}</main>
    </div>
  )
}
