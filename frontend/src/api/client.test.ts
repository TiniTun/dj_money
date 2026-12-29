import { afterEach, expect, it, vi } from 'vitest'
import { api } from './client'
import { redirectToLogin } from './redirect'

vi.mock('./redirect', () => ({ redirectToLogin: vi.fn() }))

afterEach(() => {
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

it('redirects to Django login on 401', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(null, { status: 401 })))
  await api.GET('/api/me')
  expect(redirectToLogin).toHaveBeenCalled()
})

it('does not redirect on a successful response', async () => {
  const body = { username: 'u', default_currency: 'AUD', currencies: ['AUD'] }
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue(
      new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    ),
  )
  const { data } = await api.GET('/api/me')
  expect(data).toEqual(body)
  expect(redirectToLogin).not.toHaveBeenCalled()
})

it('sends the CSRF token with writes only', async () => {
  document.cookie = 'csrftoken=token123'
  const fetchMock = vi.fn(async (_request: Request) => new Response('{}', { status: 200 }))
  vi.stubGlobal('fetch', fetchMock)
  await api.POST('/api/review/{transaction_id}', {
    params: { path: { transaction_id: 1 } },
    body: { category_id: 2, remember: false },
  })
  await api.GET('/api/me')
  expect(fetchMock.mock.calls.map(([request]) => request.headers.get('X-CSRFToken'))).toEqual(['token123', null])
})
