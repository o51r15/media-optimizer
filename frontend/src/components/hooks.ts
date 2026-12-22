import { useCallback, useEffect, useRef, useState } from 'react'
import { api, type Server } from '../api'

/** Fetch a value now and every `ms` milliseconds while mounted. */
export function usePoll<T>(load: () => Promise<T>, ms = 3000, deps: unknown[] = [], onData?: (value: T) => void) {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<string | null>(null)
  const query = useRef({ load, onData })
  useEffect(() => { query.current = { load, onData } })
  const sequence = useRef({ next: 0, applied: 0 })
  const refresh = useCallback(() => {
    const state = sequence.current
    const id = ++state.next
    const request = query.current
    request.load().then(value => {
      if (id <= state.applied) return
      state.applied = id
      setData(value)
      setError(null)
      request.onData?.(value)
    }, e => {
      if (id <= state.applied) return
      state.applied = id
      setError(String(e.message ?? e))
    })
  }, [])
  // Callers supply JSON-friendly filters and IDs. Retire stale requests when these change.
  const filters = JSON.stringify(deps)
  useEffect(() => {
    const state = sequence.current
    refresh()
    const look = () => { if (!document.hidden) refresh() }
    const timer = ms ? setInterval(look, ms) : undefined
    if (ms) document.addEventListener('visibilitychange', look)
    return () => {
      state.applied = state.next
      clearInterval(timer)
      document.removeEventListener('visibilitychange', look)
    }
  }, [ms, refresh, filters])
  return { data, error, refresh }
}

/** Whether an approved original moves to the recovery folder; false: it is deleted. Undefined until it is known. */
export function useKeepOriginals(): boolean | undefined {
  const { data } = usePoll(() => api.get<{ keep_originals?: boolean }>('/api/settings'), 0)
  return data ? !!data.keep_originals : undefined
}

type Language = { code: string; name: string }
export const useLanguages = () => usePoll(() => api.get<Language[]>('/api/subtitle-languages'), 0).data
export const useMyLanguages = () => usePoll(() => api.get<{ subtitle_languages: string[] }>('/api/settings'), 0)

export function useServer(app: string) {
  const url = `/api/integrations/${app}`
  const { data, error, refresh } = usePoll(() => api.get<Server>(url), 10000)
  const [err, setErr] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const act = (p: Promise<unknown>) => {
    setBusy(true)
    return p.then(() => { setErr(null); return true }).catch(e => { setErr(String(e.message)); return false })
      .finally(() => { setBusy(false); refresh() })
  }
  return { url, data, error: error ?? err, busy, act }
}
