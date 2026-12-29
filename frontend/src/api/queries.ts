import { useInfiniteQuery, useQuery } from '@tanstack/react-query'
import { api } from './client'

// openapi-fetch does not throw on HTTP errors: it returns `data` only for 2xx
// responses, so a missing `data` means the request failed. We throw then,
// so that TanStack Query puts the query into the error state.

export function useMe() {
  return useQuery({
    queryKey: ['me'],
    queryFn: async () => {
      const { data, response } = await api.GET('/api/me')
      if (!data) throw new Error(`GET /api/me failed: ${response.status}`)
      return data
    },
  })
}

// The currency is '' until /api/me has loaded, so the three queries below
// that depend on it stay disabled until then.
export function useSummary(currency: string) {
  return useQuery({
    queryKey: ['summary', currency],
    enabled: currency !== '',
    queryFn: async () => {
      const { data, response } = await api.GET('/api/dashboard/summary', {
        params: { query: { currency } },
      })
      if (!data) throw new Error(`GET /api/dashboard/summary failed: ${response.status}`)
      return data
    },
  })
}

export function useCategories(currency: string, period: 'week' | 'month') {
  return useQuery({
    queryKey: ['categories', currency, period],
    enabled: currency !== '',
    queryFn: async () => {
      const { data, response } = await api.GET('/api/dashboard/categories', {
        params: { query: { currency, period } },
      })
      if (!data) throw new Error(`GET /api/dashboard/categories failed: ${response.status}`)
      return data
    },
  })
}

export function useRecent(currency: string) {
  return useQuery({
    queryKey: ['recent', currency],
    enabled: currency !== '',
    queryFn: async () => {
      const { data, response } = await api.GET('/api/dashboard/transactions/recent', {
        params: { query: { currency } },
      })
      if (!data) throw new Error(`GET /api/dashboard/transactions/recent failed: ${response.status}`)
      return data
    },
  })
}

export function useStatus() {
  return useQuery({
    queryKey: ['status'],
    queryFn: async () => {
      const { data, response } = await api.GET('/api/dashboard/status')
      if (!data) throw new Error(`GET /api/dashboard/status failed: ${response.status}`)
      return data
    },
  })
}

export type ReviewTab = 'pending' | 'applied'

export function useReview(tab: ReviewTab) {
  return useInfiniteQuery({
    queryKey: ['review', tab],
    // A reload would drop the cards whose choice has not been sent yet.
    staleTime: Infinity,
    initialPageParam: undefined as number | undefined,
    queryFn: async ({ pageParam }) => {
      const { data, response } = await api.GET('/api/review', { params: { query: { tab, after: pageParam } } })
      if (!data) throw new Error(`GET /api/review failed: ${response.status}`)
      return data
    },
    getNextPageParam: (page) => (page.has_more ? page.items.at(-1)?.id : undefined),
  })
}

export function useReviewCategories() {
  return useQuery({
    queryKey: ['review-categories'],
    queryFn: async () => {
      const { data, response } = await api.GET('/api/review/categories')
      if (!data) throw new Error(`GET /api/review/categories failed: ${response.status}`)
      return data
    },
  })
}

// Returns the expenses that got the category: with `remember` also others from the same place.
export async function chooseCategory(id: number, categoryId: number, remember: boolean): Promise<number[]> {
  const { data, response } = await api.POST('/api/review/{transaction_id}', {
    params: { path: { transaction_id: id } },
    body: { category_id: categoryId, remember },
  })
  if (!data) throw new Error(`POST /api/review/${id} failed: ${response.status}`)
  return data.updated
}

// The owner agrees with Claude's categories. Returns the expenses that were confirmed.
export async function confirmCategories(ids: number[]): Promise<number[]> {
  const { data, response } = await api.POST('/api/review/confirm', { body: { ids } })
  if (!data) throw new Error(`POST /api/review/confirm failed: ${response.status}`)
  return data.updated
}
