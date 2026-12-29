import { useState } from 'react'
import { useReviewCategories } from '@/api/queries'
import type { components } from '@/api/schema'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'

type CategorySearchProps = {
  onChoose: (category: components['schemas']['HintOut']) => void
}

// All categories, filtered by their own name or the name of the parent.
export function CategorySearch({ onChoose }: CategorySearchProps) {
  const { data: categories, isError } = useReviewCategories()
  const [query, setQuery] = useState('')

  if (isError) {
    return (
      <Alert variant="destructive">
        <AlertDescription>Не удалось загрузить категории</AlertDescription>
      </Alert>
    )
  }
  if (!categories) return <Skeleton className="h-40" />

  const text = query.trim().toLowerCase()
  const found = categories.filter(({ name, parent }) => `${name} ${parent ?? ''}`.toLowerCase().includes(text))
  return (
    <div className="flex flex-col gap-2">
      <input
        type="search"
        aria-label="Поиск категории"
        placeholder="Поиск категории"
        autoFocus
        // 16px on phones: iOS zooms the page into inputs with smaller text
        className="h-9 rounded-lg border border-input bg-background px-2.5 text-base outline-none focus-visible:ring-3 focus-visible:ring-ring/50 md:text-sm"
        value={query}
        onChange={(event) => setQuery(event.target.value)}
      />
      {found.length === 0 ? (
        <p className="py-2 text-muted-foreground">Ничего не найдено</p>
      ) : (
        <ul className="max-h-60 overflow-y-auto">
          {found.map((category) => (
            <li key={category.id}>
              <Button variant="ghost" size="lg" className="w-full justify-start" onClick={() => onChoose(category)}>
                {category.name}{' '}
                {category.parent && <span className="font-normal text-muted-foreground">{category.parent}</span>}
              </Button>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
