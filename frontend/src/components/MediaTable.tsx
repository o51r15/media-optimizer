import { ArrowDown, ArrowUp, Captions, ChevronLeft, ChevronRight, ListPlus, X } from 'lucide-react'
import { type ReactNode, useState } from 'react'
import {
  api, bytes, duration, formatAudioSummary, formatCodec, formatResolution,
  type Media, type MediaCounts, plural, savings, syncSubtitles,
} from '../api'
import MediaDetailDrawer from './MediaDetailDrawer'
import { useQueueVideos } from './QueueVideos'
import { Hint, MediaStatus, StatusHelp } from './Status'
import { Button, Empty, ErrorNote } from './ui'
import { usePoll } from './hooks'

const LIMIT = 200
const SAVINGS_KEY = 'movies.minEstimatedSavings'
function movieMinimum() {
  try {
    const value = localStorage.getItem(SAVINGS_KEY)
    if (value !== null && Number(value) >= 0 && Number(value) <= 100) return value
  } catch { /* The filter still works without browser storage. */ }
  return '20'
}

type FilterChip = { value: string; label: string; countKey: keyof MediaCounts; always?: boolean }
const CHIPS: FilterChip[] = [
  { value: '', label: 'All', countKey: 'all', always: true },
  { value: 'eligible', label: 'Ready to convert', countKey: 'eligible', always: true },
  { value: 'dolby_vision', label: 'Dolby Vision', countKey: 'dolby_vision' },
  { value: 'needs_review', label: 'Your call', countKey: 'needs_review' },
  { value: 'skipped', label: 'Left alone', countKey: 'skipped' },
  { value: 'queued', label: 'In the queue', countKey: 'queued' },
  { value: 'review_required', label: 'Waiting for approval', countKey: 'review_required' },
  { value: 'completed', label: 'Converted here', countKey: 'completed' },
  { value: 'failed', label: 'Failed', countKey: 'failed' },
]

type Col = { key: string; label: string; sort?: string; render: (m: Media) => ReactNode; right?: boolean }

const MOVIE_COLS: Col[] = [
  {
    key: 'title', label: 'Title', sort: 'title',
    render: m => (
      <div className="min-w-0">
        <div className="font-medium">{m.title}{m.year ? <span className="text-muted font-normal"> ({m.year})</span> : null}</div>
        <div className="text-xs text-muted">{duration(m.duration_s)}{m.bitrate ? ` · ${(m.bitrate / 1e6).toFixed(1)} Mb/s` : ''}</div>
      </div>
    ),
  },
  {
    key: 'video', label: 'Video', sort: 'resolution',
    render: m => (
      <div className="whitespace-nowrap">
        <div>{formatResolution(m.resolution)}{m.hdr ? <span className="ml-1.5 text-warn text-xs">{m.hdr}</span> : null}</div>
        <div className="text-xs text-muted">{formatCodec(m.video_codec)}</div>
      </div>
    ),
  },
  {
    key: 'audio', label: 'Audio',
    render: m => {
      const a = formatAudioSummary(m.audio_codecs)
      return a.full !== a.short
        ? <Hint text={`Audio tracks: ${a.full}`}><span className="text-muted whitespace-nowrap">{a.short}</span></Hint>
        : <span className="text-muted whitespace-nowrap">{a.short}</span>
    },
  },
  {
    key: 'size', label: 'Size', sort: 'size', right: true,
    render: m => (
      <div>
        <div>{bytes(m.size_bytes)}</div>
        {m.est_size_bytes != null && <div className="text-xs text-muted">→ {bytes(m.est_size_bytes)}</div>}
      </div>
    ),
  },
  {
    key: 'save', label: 'Savings', sort: 'savings', right: true,
    render: m => {
      const s = savings(m)
      if (s == null) return <span className="text-muted">–</span>
      return <div className={s > 0 ? 'text-good' : 'text-muted'}>{bytes(s)}
        {m.last_output_size != null && <div className="text-xs text-muted">Last run</div>}
      </div>
    },
  },
  {
    key: 'percent', label: 'Savings %', sort: 'savings_pct', right: true,
    render: m => {
      const s = savings(m)
      if (s == null || !m.size_bytes) return <span className="text-muted">–</span>
      const pct = 100 * s / m.size_bytes
      return <span className={s > 0 ? 'text-good' : 'text-muted'}>{Number(pct.toFixed(2))}%</span>
    },
  },
  { key: 'status', label: 'Status', sort: 'status', render: m => <MediaStatus m={m} /> },
]

export default function MediaTable({ params, firstColumn }: { params: Record<string, string>; firstColumn?: Col }) {
  const cols = firstColumn ? [firstColumn, ...MOVIE_COLS.slice(1)] : MOVIE_COLS
  const movies = params.kind === 'movies'
  const [minimum, setMinimum] = useState(() => movies ? movieMinimum() : '')
  const [sort, setSort] = useState(movies ? 'savings_pct' : 'size')
  const [order, setOrder] = useState<'asc' | 'desc'>('desc')
  const [q, setQ] = useState('')
  const [codec, setCodec] = useState('')
  const [status, setStatus] = useState('')
  const [offset, setOffset] = useState(0)
  const [sel, setSel] = useState<Set<number>>(new Set())
  const [detailId, setDetailId] = useState<number | null>(null)

  const resetFilter = () => {
    setSel(new Set())
    setOffset(0)
    setDetailId(null)
  }
  const filterSavings = (value: string) => {
    if (value !== '' && !(Number(value) >= 0 && Number(value) <= 100)) return
    resetFilter()
    setMinimum(value)
    try { localStorage.setItem(SAVINGS_KEY, value) } catch { /* session only */ }
  }
  const qs = new URLSearchParams({
    ...params,
    sort,
    order,
    limit: String(LIMIT),
    offset: String(offset),
    ...(minimum !== '' ? { min_savings_pct: minimum } : {}),
    ...(q ? { q } : {}),
    ...(codec ? { codec } : {}),
    ...(status ? { status } : {}),
  })
  const query = qs.toString()
  const { data: loaded, error, refresh } = usePoll(
    async () => ({ ...await api.get<{ total: number; items: Media[]; counts?: MediaCounts }>(`/api/media?${query}`), query }),
    10000,
    [query],
    result => { if (offset && offset >= result.total) setOffset(0) },
  )

  const data = loaded?.query === query ? loaded : null

  const toggleSort = (s?: string) => {
    if (!s) return
    setOffset(0)
    if (s === sort) setOrder(order === 'asc' ? 'desc' : 'asc')
    else { setSort(s); setOrder('desc') }
  }

  const { start, msg, setMsg, notice, busy } = useQueueVideos(() => { setSel(new Set()); refresh() })
  const syncSubs = async (ids: number[]) => {
    try { setMsg(await syncSubtitles({ media_ids: ids })); setSel(new Set()) }
    catch (e) { setMsg(String((e as Error).message)) }
  }

  const items = data?.items ?? []
  const total = data?.total ?? 0
  const counts = data?.counts
  const all = items.length > 0 && items.every(m => sel.has(m.id))
  const detailMedia = detailId != null ? items.find(m => m.id === detailId) ?? null : null
  const chosen = items.filter(m => sel.has(m.id))
  const selectedSavings = chosen.length < sel.size ? 0 : chosen  // unknown for videos on other pages
    .reduce((n, m) => { const s = savings(m); return n + (s && s > 0 ? s : 0) }, 0)

  const visibleChips = CHIPS.filter(c => {
    if (c.always || status === c.value) return true
    if (!counts) return false
    if (c.value === 'needs_review') return counts.needs_review > counts.dolby_vision
    return counts[c.countKey] > 0
  })

  return (
    <div>
      <ErrorNote error={error} />
      <div className="flex flex-wrap items-center gap-2 mb-3">
        <input
          value={q}
          onChange={e => { setQ(e.target.value); resetFilter() }}
          placeholder="Search…"
          aria-label="Search"
          className="h-8 px-3 rounded-md bg-panel border border-line text-sm w-56"
        />
        <select
          value={codec}
          onChange={e => { setCodec(e.target.value); resetFilter() }}
          aria-label="Codec"
          className="h-8 px-2 rounded-md bg-panel border border-line text-sm"
        >
          <option value="">All codecs</option>
          {['h264', 'hevc', 'av1', 'mpeg2video', 'vc1', 'mpeg4'].map(c => (
            <option key={c} value={c}>{formatCodec(c)}</option>
          ))}
        </select>
        {movies && <div className="inline-flex items-center gap-2 text-sm">
          <label className="inline-flex items-center gap-1.5">
            Minimum savings
            <input type="number" aria-label="Minimum estimated savings (%)" min="0" max="100" step="any"
              placeholder="Any" value={minimum} onChange={e => filterSavings(e.target.value)}
              className="h-8 w-20 px-2 rounded-md bg-panel border border-line tabular-nums" /> %
          </label>
          {minimum !== '' && <button type="button" onClick={() => filterSavings('')} className="text-accent hover:underline">Clear minimum</button>}
        </div>}
        <span className="text-sm text-muted">{data ? plural(total, 'file') : '…'}</span>
        <div className="flex-1" />
        {msg && <span className="text-sm text-muted">{msg}</span>}
        <Button disabled={!sel.size} onClick={() => syncSubs([...sel])} title="Match subtitle timing to the speech in the video">
          <Captions size={14} /> Sync subtitles
        </Button>
        <Button kind="primary" disabled={!sel.size || busy} onClick={() => start({ media_ids: [...sel] })}>
          <ListPlus size={14} /> Convert {sel.size || ''}…
        </Button>
      </div>

      <div className="flex flex-wrap items-center gap-1.5 mb-3" role="group" aria-label="Filter by status">
        {visibleChips.map(c => {
          const active = status === c.value
          const n = counts ? counts[c.countKey] : null
          return (
            <button
              key={c.value || 'all'}
              type="button"
              aria-pressed={active}
              onClick={() => { setStatus(c.value); resetFilter() }}
              className={`inline-flex items-center gap-1.5 px-2.5 h-7 rounded-full border text-xs transition-colors ${
                active ? 'border-accent bg-accent/15 text-accent' : 'border-line bg-panel text-muted hover:text-fg hover:bg-panel2'
              }`}
            >
              <span>{c.label}</span>
              {n != null && <span className="tabular-nums opacity-80">{n}</span>}
            </button>
          )
        })}
      </div>

      {movies && <p className="text-xs text-muted mb-3">
        Savings use the library profile. “Last run” shows a previous result for the same file and profile.
        Other values are estimates. {minimum !== '' && 'Movies without an estimate are hidden. '}
        This filter never discards a conversion.
      </p>}
      {notice}
      <StatusHelp />

      {!data ? null : !items.length ? <Empty>{minimum !== '' ? 'No movies match. Lower or clear the minimum to see more.' : 'No media matches these filters. Add a library and run a scan.'}</Empty> : (
        <div className="overflow-x-auto rounded-lg border border-line">
          <table className="w-full text-sm">
            <thead className="bg-panel text-muted text-xs uppercase">
              <tr>
                <th className="w-8 px-3">
                  <input
                    type="checkbox"
                    aria-label="Select all"
                    checked={all}
                    onChange={() => { const n = new Set(sel); items.forEach(m => all ? n.delete(m.id) : n.add(m.id)); setSel(n) }}
                  />
                </th>
                {cols.map(c => (
                  <th
                    key={c.key}
                    className={`px-3 py-2 font-medium whitespace-nowrap ${c.right ? 'text-right' : 'text-left'} ${c.sort ? 'cursor-pointer select-none hover:text-fg' : ''}`}
                    onClick={() => toggleSort(c.sort)}
                  >
                    {c.label}
                    {c.sort === sort && (order === 'asc'
                      ? <ArrowUp size={12} className="inline ml-1" />
                      : <ArrowDown size={12} className="inline ml-1" />)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {items.map(m => (
                <tr
                  key={m.id}
                  onClick={() => setDetailId(m.id)}
                  className="border-t border-line hover:bg-panel2 cursor-pointer"
                >
                  <td className="px-3" onClick={e => e.stopPropagation()}>
                    <input
                      type="checkbox"
                      aria-label={`Select ${m.title ?? m.path}`}
                      checked={sel.has(m.id)}
                      onChange={() => {
                        const n = new Set(sel)
                        if (n.has(m.id)) n.delete(m.id)
                        else n.add(m.id)
                        setSel(n)
                      }}
                    />
                  </td>
                  {cols.map(c => (
                    <td key={c.key} className={`px-3 py-2 align-middle ${c.right ? 'text-right whitespace-nowrap' : ''}`}>
                      {c.render(m)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {total > LIMIT && (
        <div className="mt-3 flex items-center justify-between gap-3 text-sm text-muted">
          <span>Showing {offset + 1}–{Math.min(offset + items.length, total)} of {total}</span>
          <div className="flex gap-2">
            <Button disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - LIMIT))}>
              <ChevronLeft size={14} /> Previous
            </Button>
            <Button disabled={offset + LIMIT >= total} onClick={() => setOffset(offset + LIMIT)}>
              Next <ChevronRight size={14} />
            </Button>
          </div>
        </div>
      )}

      {sel.size > 0 && (
        <div className="sticky bottom-3 z-20 mt-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-accent/40 bg-panel px-4 py-2.5 shadow-xl">
          <div className="text-sm">
            <b>{plural(sel.size, 'video')}</b> selected{chosen.length < sel.size && <span className="text-muted"> · {sel.size - chosen.length} not in this list</span>}
            {selectedSavings > 0 && <span className="text-muted"> · <span className="text-good">saves about {bytes(selectedSavings)}</span></span>}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button onClick={() => setSel(new Set())}><X size={14} /> Clear</Button>
            <Button onClick={() => syncSubs([...sel])}><Captions size={14} /> Sync subtitles</Button>
            <Button kind="primary" disabled={busy} onClick={() => start({ media_ids: [...sel] })}>
              <ListPlus size={14} /> Convert {sel.size}…
            </Button>
          </div>
        </div>
      )}

      {detailMedia && (
        <MediaDetailDrawer
          media={detailMedia}
          busy={busy}
          onClose={() => setDetailId(null)}
          onConvert={m => start({ media_ids: [m.id] })}
          onSyncSubtitles={m => syncSubs([m.id])}
        />
      )}
    </div>
  )
}
