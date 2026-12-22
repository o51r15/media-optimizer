import { Search } from 'lucide-react'
import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, type SubtitleOverview as Overview, type SubtitleSource } from '../api'
import { FindAll, Searching } from './SubtitleOverview'
import { Button } from './ui'
import { languageNames } from './languages'
import { usePoll } from './hooks'

const movies = (n: number) => `${n.toLocaleString()} ${n === 1 ? 'movie' : 'movies'}`

/** Option 2 of the Convert window for several movies: find text subtitles for those that have none, and how far it is. */
export default function FindForMany({ ids, count, code, onRunning }: {
  ids: number[]; count: number; code: string; onRunning: (running: boolean) => void
}) {
  const [asking, setAsking] = useState(false)
  const [started, setStarted] = useState(false)
  const { data: sources } = usePoll(() => api.get<SubtitleSource[]>('/api/subtitle-sources'), 0)
  const { data: o, refresh } = usePoll(() => api.get<Overview>(`/api/subtitles/overview?limit=1&language=${encodeURIComponent(code)}`),
    started ? 2000 : 0, [started, code], result => { if (result.bulk?.running) setStarted(true) })
  const b = o?.bulk
  const running = !!b?.running
  useEffect(() => { onRunning(running) }, [running, onRunning])
  const usable = sources?.filter(s => s.enabled && s.ready) ?? []
  return <>
    {running && b ? <Searching b={b} now={o?.now ?? null} onStop={() => { api.post('/api/subtitles/cancel').then(refresh) }} />
      : <div className="flex flex-wrap items-center gap-2">
        {count > 0 && <Button kind="soft" disabled={!usable.length} title={usable.length ? undefined : 'Set up a source in Settings first'} onClick={() => setAsking(true)}>
          <Search size={14} /> Find text subtitles for {movies(count)}…</Button>}
        {started && b && <span role="status" className="text-sm text-good">Finished: {b.saved.toLocaleString()} of {movies(b.total)} got a subtitle.</span>}</div>}
    {sources && !usable.length && count > 0 && <p className="mt-2 text-sm text-warn">Finding subtitles needs a source first. Connect Plex, or set up a subtitle site, in <Link to="/settings#subtitle-sources" className="underline">Settings</Link>.</p>}
    {asking && <FindAll ids={ids} count={count} language={languageNames([code])} code={code} sources={usable}
      onClose={s => { setAsking(false); if (s) { setStarted(true); refresh() } }} />}
  </>
}
