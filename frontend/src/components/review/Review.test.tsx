import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { components } from '@/api/schema'
import { Review } from './Review'

type Item = components['schemas']['ReviewItemOut']
type Choice = components['schemas']['ReviewChoiceIn']

const CAFE = { id: 1, name: 'Кафе' }
const HOME = { id: 2, name: 'Для дома' }

function item(id: number, fields: Partial<Item> = {}): Item {
  return {
    id,
    date: '2026-10-21',
    title: `Place ${id}`,
    account: 'Card',
    amount: 38,
    currency: 'AUD',
    hints: [CAFE, HOME],
    can_remember: true,
    mixed: false,
    same_place: 0,
    ...fields,
  }
}

type Fixtures = {
  pages?: Item[][]
  total?: number
  // The answer to a choice: ids that got the category, or null for a server error
  updated?: (id: number, choice: Choice) => number[] | null
}

function mockApi({ pages = [[item(1)]], total, updated = (id) => [id] }: Fixtures = {}) {
  const choices: { id: number; choice: Choice; csrf: string | null }[] = []
  const reads: string[] = []
  vi.stubGlobal('fetch', async (request: Request) => {
    const url = new URL(request.url)
    const json = (body: unknown, status = 200) =>
      new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
    if (request.method === 'POST') {
      const id = Number(url.pathname.split('/').pop())
      const choice = (await request.json()) as Choice
      choices.push({ id, choice, csrf: request.headers.get('X-CSRFToken') })
      const ids = updated(id, choice)
      return ids ? json({ updated: ids }) : json({}, 500)
    }
    reads.push(url.pathname + url.search)
    switch (url.pathname) {
      case '/api/me':
        return json({ username: 'u', default_currency: 'AUD', currencies: ['AUD'] })
      case '/api/review/categories':
        return json([
          { ...HOME, parent: null },
          { ...CAFE, parent: 'Еда' },
          { id: 3, name: 'Спорт', parent: null },
        ])
      case '/api/review': {
        const after = Number(url.searchParams.get('after'))
        const index = after ? pages.findIndex((page) => page.at(-1)?.id === after) + 1 : 0
        return json({ total: total ?? pages.flat().length, has_more: index < pages.length - 1, items: pages[index] })
      }
      default:
        return json({}, 404)
    }
  })
  return { choices, reads }
}

function renderReview() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <Review />
    </QueryClientProvider>,
  )
}

// Fake timers: lets the requests finish and moves the clock forward.
const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms))

async function open(fixtures?: Fixtures) {
  const api = mockApi(fixtures)
  renderReview()
  await wait(50)
  return api
}

const card = (title: string) => within(screen.getByRole('listitem', { name: title }))
const press = (title: string, button: string | RegExp) =>
  fireEvent.click(card(title).getByRole('button', { name: button }))

beforeEach(() => {
  vi.useFakeTimers()
  document.cookie = 'csrftoken=token123'
})

afterEach(() => {
  cleanup()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

it('shows the expense and the size of the queue', async () => {
  await open({ total: 7 })
  expect(screen.getByText('В очереди: 7')).toBeInTheDocument()
  expect(card('Place 1').getByText(/38,00/)).toBeInTheDocument()
  expect(card('Place 1').getByText(/21 окт\. 2026.*Card/)).toBeInTheDocument()
})

it('sends the choice after five seconds and removes the card', async () => {
  const { choices } = await open({ pages: [[item(1), item(2)]] })
  press('Place 1', 'Кафе')
  await wait(4900)
  expect(choices).toEqual([])
  expect(card('Place 1').getByText('Кафе')).toBeInTheDocument()
  await wait(200)
  expect(choices).toEqual([{ id: 1, choice: { category_id: 1, remember: false }, csrf: 'token123' }])
  expect(screen.queryByText('Place 1')).not.toBeInTheDocument()
  expect(screen.getByText('Place 2')).toBeInTheDocument()
  expect(screen.getByText('В очереди: 1')).toBeInTheDocument()
})

it('can be undone within five seconds', async () => {
  const { choices } = await open()
  press('Place 1', 'Кафе')
  await wait(4000)
  press('Place 1', 'Отменить')
  await wait(10_000)
  expect(choices).toEqual([])
  expect(card('Place 1').getByRole('button', { name: 'Для дома' })).toBeInTheDocument()
})

it('does not send anything when the page is closed earlier', async () => {
  const { choices } = await open()
  press('Place 1', 'Кафе')
  cleanup()
  await wait(10_000)
  expect(choices).toEqual([])
})

it('returns the card with a message when saving fails', async () => {
  let works = false
  const { choices } = await open({ updated: (id) => (works ? [id] : null) })
  press('Place 1', 'Кафе')
  await wait(5100)
  expect(card('Place 1').getByRole('alert')).toHaveTextContent('Не удалось сохранить')
  works = true
  press('Place 1', 'Кафе')
  await wait(5100)
  expect(choices).toHaveLength(2)
  expect(screen.getByText('Всё разобрано')).toBeInTheDocument()
})

it('finds any other category by name or parent', async () => {
  const { choices } = await open()
  press('Place 1', 'Другая…')
  await wait(50)
  const search = card('Place 1').getByRole('searchbox', { name: 'Поиск категории' })
  fireEvent.change(search, { target: { value: 'еда' } })
  expect(card('Place 1').getByRole('button', { name: 'Кафе Еда' })).toBeInTheDocument()
  expect(card('Place 1').queryByRole('button', { name: 'Спорт' })).not.toBeInTheDocument()
  fireEvent.change(search, { target: { value: 'йога' } })
  expect(card('Place 1').getByText('Ничего не найдено')).toBeInTheDocument()
  fireEvent.change(search, { target: { value: 'СПОРТ' } })
  press('Place 1', 'Спорт')
  await wait(5100)
  expect(choices[0].choice.category_id).toBe(3)
})

it('"always" removes the other expenses of the place, also from the counter', async () => {
  const shop = { title: 'Shop', same_place: 2 }
  const { choices } = await open({
    // The third expense of the place is not loaded yet
    pages: [[item(1, shop), item(2, { ...shop, title: 'SHOP' }), item(3)], [item(4)]],
    total: 5,
    updated: () => [1, 2, 9],
  })
  fireEvent.click(card('Shop').getByRole('checkbox', { name: 'Всегда так для этого места (ещё 2 в очереди)' }))
  press('Shop', 'Кафе')
  await wait(5100)
  expect(choices[0].choice).toEqual({ category_id: 1, remember: true })
  expect(screen.queryByText('SHOP')).not.toBeInTheDocument()
  expect(screen.getByText('Place 3')).toBeInTheDocument()
  expect(screen.getByText('В очереди: 2')).toBeInTheDocument()
})

it('keeps a different choice made for the same place while "always" was being saved', async () => {
  const { choices } = await open({
    pages: [[item(1, { title: 'Shop' }), item(2, { title: 'SHOP' })]],
    updated: (id, choice) => (choice.remember ? [1, 2] : [id]),
  })
  fireEvent.click(card('Shop').getByRole('checkbox'))
  press('Shop', 'Кафе')
  await wait(1000)
  press('SHOP', 'Для дома')
  await wait(4500)
  expect(card('SHOP').getByText('Для дома')).toBeInTheDocument()
  await wait(1000)
  expect(choices.map(({ id, choice }) => [id, choice.category_id])).toEqual([
    [1, 1],
    [2, 2],
  ])
  expect(screen.getByText('Всё разобрано')).toBeInTheDocument()
})

it('counts down the other expenses of the place', async () => {
  const shop = { title: 'Shop', same_place: 1 }
  await open({ pages: [[item(1, shop), item(2, { ...shop, title: 'SHOP' })]] })
  press('Shop', 'Кафе')
  await wait(5100)
  expect(card('SHOP').getByRole('checkbox', { name: 'Всегда так для этого места' })).toBeInTheDocument()
})

it('warns about a mixed place and hides "always" without a place', async () => {
  await open({ pages: [[item(1, { mixed: true }), item(2, { can_remember: false })]] })
  expect(card('Place 1').getByText('Здесь бывали разные категории')).toBeInTheDocument()
  expect(card('Place 2').queryByRole('checkbox')).not.toBeInTheDocument()
})

it('shows an expense without a currency and without hints', async () => {
  await open({ pages: [[item(1, { currency: null, hints: [], title: '' })]] })
  expect(card('Без описания').getByText('38,00')).toBeInTheDocument()
  expect(card('Без описания').getByRole('button', { name: 'Другая…' })).toBeInTheDocument()
})

it('loads the next page after the last shown card', async () => {
  const { reads } = await open({ pages: [[item(1), item(2)], [item(3)]] })
  press('Place 2', 'Кафе')
  await wait(5100)
  fireEvent.click(screen.getByRole('button', { name: 'Показать ещё' }))
  await wait(50)
  expect(reads).toContain('/api/review?after=2')
  expect(screen.getByText('Place 1')).toBeInTheDocument()
  expect(screen.getByText('Place 3')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Показать ещё' })).not.toBeInTheDocument()
})

it('does not reload the queue when the window gets focus, so that a choice is not lost', async () => {
  const { reads } = await open()
  await wait(60_000)
  act(() => {
    window.dispatchEvent(new Event('visibilitychange'))
  })
  await wait(50)
  expect(reads.filter((url) => url === '/api/review')).toHaveLength(1)
})

it('says that the queue is empty', async () => {
  await open({ pages: [[]] })
  expect(screen.getByText('Всё разобрано')).toBeInTheDocument()
})

it('says that the queue could not be loaded', async () => {
  vi.stubGlobal('fetch', async () => new Response('{}', { status: 500 }))
  renderReview()
  await wait(50)
  expect(screen.getByRole('alert')).toHaveTextContent('Не удалось загрузить очередь')
})
