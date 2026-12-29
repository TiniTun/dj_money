import { useEffect, useRef, useState } from 'react'
import type { components } from '@/api/schema'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import { formatAmount, formatDate } from '@/lib/format'
import { CategorySearch } from './CategorySearch'

const UNDO_MS = 5000

type Category = components['schemas']['HintOut']

type ReviewCardProps = {
  item: components['schemas']['ReviewItemOut']
  // Other expenses of the same place that are still in the queue
  samePlace: number
  // The expense has left this tab
  done: boolean
  onChoose: (categoryId: number, remember: boolean) => Promise<void>
  // The card is counting down to sending a choice, so "all correct" must not include it
  onBusyChange: (busy: boolean) => void
}

export function ReviewCard({ item, samePlace, done, onChoose, onBusyChange }: ReviewCardProps) {
  const [choice, setChoice] = useState<Category | null>(null)
  const [isSaving, setIsSaving] = useState(false)
  const [failed, setFailed] = useState(false)
  const [remember, setRemember] = useState(false)
  const [searching, setSearching] = useState(false)
  const timer = useRef<number | undefined>(undefined)

  // Leaving the page before the choice is sent keeps the expense in the queue.
  useEffect(() => () => window.clearTimeout(timer.current), [])

  function choose(category: Category) {
    setChoice(category)
    setFailed(false)
    setSearching(false)
    onBusyChange(true)
    timer.current = window.setTimeout(async () => {
      setIsSaving(true)
      try {
        await onChoose(category.id, remember)
      } catch {
        setFailed(true)
      }
      setIsSaving(false)
      setChoice(null)
      onBusyChange(false)
    }, UNDO_MS)
  }

  function undo() {
    window.clearTimeout(timer.current)
    setChoice(null)
    onBusyChange(false)
  }

  // "Always" on another card can categorize this expense too. The owner's own
  // choice on this card still has to be sent, so the card waits for it.
  if (done && !choice && !failed) return null

  const claudeAnswer = item.category
  const title = item.title || 'Без описания'
  return (
    <li aria-label={title}>
      <Card size="sm">
        <CardContent className="flex flex-col gap-3">
          <div className="flex items-start justify-between gap-3">
            <div className="min-w-0">
              <div className="font-medium break-words">{title}</div>
              <div className="text-xs text-muted-foreground">
                {formatDate(item.date)} · {item.account}
              </div>
            </div>
            <div className="shrink-0 font-medium">{formatAmount(item.amount, item.currency)}</div>
          </div>

          {choice ? (
            <div role="status" className="flex h-9 items-center justify-between gap-3">
              <span>{choice.name}</span>
              {isSaving ? (
                <span className="text-muted-foreground">Сохраняю…</span>
              ) : (
                <Button variant="ghost" size="lg" onClick={undo}>
                  Отменить
                </Button>
              )}
            </div>
          ) : (
            <>
              {failed && (
                <Alert variant="destructive">
                  <AlertDescription>Не удалось сохранить. Попробуйте ещё раз.</AlertDescription>
                </Alert>
              )}
              {claudeAnswer && <div>{claudeAnswer.name}</div>}
              <div className="flex flex-wrap gap-2">
                {claudeAnswer ? (
                  <Button variant="secondary" size="lg" onClick={() => choose(claudeAnswer)}>
                    Верно
                  </Button>
                ) : (
                  item.hints.map((hint) => (
                    <Button key={hint.id} variant="secondary" size="lg" onClick={() => choose(hint)}>
                      {hint.name}
                    </Button>
                  ))
                )}
                <Button
                  variant="outline"
                  size="lg"
                  aria-expanded={searching}
                  onClick={() => setSearching(!searching)}
                >
                  Другая…
                </Button>
              </div>
              {searching && <CategorySearch onChoose={choose} />}
              {item.can_remember && (
                <div>
                  <label className="flex min-h-6 items-center gap-2">
                    <input
                      type="checkbox"
                      className="size-4 shrink-0 accent-primary"
                      checked={remember}
                      onChange={(event) => setRemember(event.target.checked)}
                    />
                    {`Всегда так для этого места${samePlace > 0 ? ` (ещё ${samePlace} в очереди)` : ''}`}
                  </label>
                  {item.mixed && <p className="pl-6 text-xs text-muted-foreground">Здесь бывали разные категории</p>}
                </div>
              )}
            </>
          )}
        </CardContent>
      </Card>
    </li>
  )
}
