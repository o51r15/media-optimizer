import { CheckSquare, ChevronDown, ChevronRight, ListPlus, Square } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, bytes, formatAudioSummary, formatCodec, formatResolution, type Library, mediaName, type Profile } from '../api'
import { useQueueVideos } from '../components/QueueVideos'
import { Button, Empty, ErrorNote, Page } from '../components/ui'
import { MEANING } from '../components/statusLabels'
import { useKeepOriginals, usePoll } from '../components/hooks'

type Item = { id: number; title: string | null; year: number | null; series: string | null; season: number | null; episode: number | null
  path: string; size_bytes: number; est_size_bytes: number; video_codec: string | null; resolution: string | null; hdr: string | null; audio_codecs: string | null; library: string }
type Scan = { library_id: number; running: boolean; found: number }
type Plan = { items: Item[]; left_out: Record<string, number>; needs_approval: boolean }

const CODECS: Record<string, string> = { h264: 'H.264', hevc: 'H.265', av1: 'AV1', mpeg2video: 'MPEG-2', vc1: 'VC-1', mpeg4: 'MPEG-4', vp9: 'VP9' }
const BY = {
  codec: { label: 'Format', of: (m: Item) => CODECS[m.video_codec ?? ''] ?? m.video_codec ?? 'Unknown format' },
  resolution: { label: 'Picture size', of: (m: Item) => m.resolution === '2160p' ? '4K' : m.resolution ?? 'Unknown size' },
  hdr: { label: 'HDR', of: (m: Item) => m.hdr ?? 'SDR' },
}
type By = keyof typeof BY
// The other reasons are explained in Status.tsx, the same as on the Movies page.
const LEFT: Record<string, { label: string; help: string }> = {
  ...MEANING,
  working: { label: 'In the queue or waiting for your approval', help: 'See the Conversion Queue and Review Required pages.' },
  tried: { label: 'Tried before', help: 'You turned down an earlier result with this profile, or it was only a test run. Try another profile above.' },
  dolby_vision: { label: 'Dolby Vision', help: 'Not converted on its own, because this profile would lose the Dolby Vision part. To convert one anyway, tick it on the Movies or TV Shows page and press Convert.' },
  profile: { label: 'Doesn\'t suit the profile', help: 'This profile cannot convert these without losing something. Try another profile above.' },
}
const SHOWN = 100
const sum = (list: Item[], f: (m: Item) => number) => list.reduce((n, m) => n + f(m), 0)
// Title, picture, sound and size, lined up like the Movies page.
const ROW = 'grid grid-cols-[auto_minmax(0,1fr)_auto] md:grid-cols-[auto_minmax(0,1fr)_10rem_14rem_9rem] items-center gap-x-4'

function GroupBox({ label, state, onChange }: { label: string; state: 'all' | 'some' | 'none'; onChange: () => void }) {
  const ref = useRef<HTMLInputElement>(null)
  useEffect(() => { if (ref.current) ref.current.indeterminate = state === 'some' }, [state])
  return <input ref={ref} type="checkbox" aria-label={label} checked={state === 'all'} onChange={onChange} />
}

export default function Batch() {
  const keepOriginals = useKeepOriginals()
  const [profile, setProfile] = useState('')
  const [library, setLibrary] = useState('')
  const [by, setBy] = useState<By[]>(['codec', 'resolution', 'hdr'])
  const [off, setOff] = useState<Set<number>>(new Set())  // everything is chosen unless switched off
  const [open, setOpen] = useState<Set<string>>(new Set())
  const qs = new URLSearchParams({ ...(profile ? { profile } : {}), ...(library ? { library_id: library } : {}) }).toString()
  const { data, error, refresh } = usePoll(() => api.get<Plan>(`/api/batch?${qs}`).then(p => ({ ...p, qs })), 30000, [qs])
  const { data: profiles } = usePoll(() => api.get<Profile[]>('/api/profiles'), 0)
  const { data: libs } = usePoll(() => api.get<Library[]>('/api/libraries'), 0)
  const { data: scans } = usePoll(() => api.get<Scan[]>('/api/scans'), 1500)
  const running = scans?.filter(s => s.running) ?? []
  const scanning = !!running.length
  useEffect(() => {  // show new videos while they are found, and everything at the end
    if (scans) refresh()
    if (!scanning) return
    const t = setInterval(refresh, 4000)
    return () => clearInterval(t)
  }, [scanning, !!scans, refresh])  // eslint-disable-line react-hooks/exhaustive-deps
  const { start, msg, notice, busy } = useQueueVideos(refresh)
  const groups = useMemo(() => {
    const g = new Map<string, Item[]>()
    for (const m of data?.items ?? []) {
      const key = by.map(b => BY[b].of(m)).join(' · ') || 'All videos'
      g.set(key, [...(g.get(key) ?? []), m])
    }
    return [...g].sort((a, b) => sum(b[1], m => m.size_bytes - m.est_size_bytes) - sum(a[1], m => m.size_bytes - m.est_size_bytes))
  }, [data, by])
  const chosen = (data?.items ?? []).filter(m => !off.has(m.id))
  const current = data?.qs === qs  // the list still belongs to the profile and library shown
  const flip = (ids: number[], on: boolean) => setOff(o => { const n = new Set(o); ids.forEach(i => on ? n.delete(i) : n.add(i)); return n })
  const toggle = <T,>(set: Set<T>, v: T) => { const n = new Set(set); if (n.has(v)) n.delete(v); else n.add(v); return n }
  const left = Object.entries(data?.left_out ?? {}).sort((a, b) => b[1] - a[1])

  return (
    <Page title="Batch Convert" actions={<Button kind="primary" disabled={!chosen.length || busy || !current} onClick={() => start({ media_ids: chosen.map(m => m.id) }, profile)}>
      <ListPlus size={14} /> Convert {chosen.length} {chosen.length === 1 ? 'video' : 'videos'}…</Button>}>
      <ErrorNote error={error} />
      <p className="text-sm text-muted mb-4">Everything in your libraries that is worth converting, with similar videos together. Untick what you want to leave alone, then press Convert. You choose the quality and format on the next screen, before anything starts.</p>
      <div className="flex flex-wrap items-end gap-4 mb-4 text-sm">
        <label className="flex flex-col gap-1"><span className="text-xs text-muted">Quality</span>
          <select className="inp max-w-72" value={profile} onChange={e => setProfile(e.target.value)}>
            <option value="">Each library's own profile</option>
            {profiles?.filter(p => p.key !== 'original').map(p => <option key={p.key} value={p.key}>{p.name}: {p.description}</option>)}</select></label>
        <label className="flex flex-col gap-1"><span className="text-xs text-muted">Library</span>
          <select className="inp" value={library} onChange={e => setLibrary(e.target.value)}>
            <option value="">All libraries</option>{libs?.map(l => <option key={l.id} value={l.id}>{l.name}</option>)}</select></label>
        <fieldset className="flex flex-col gap-1"><legend className="text-xs text-muted mb-1">Group by</legend>
          <div className="flex items-center gap-3 h-8">{(Object.keys(BY) as By[]).map(b =>
            <label key={b} className="flex items-center gap-1.5"><input type="checkbox" checked={by.includes(b)}
              onChange={() => setBy((Object.keys(BY) as By[]).filter(x => x === b ? !by.includes(b) : by.includes(x)))} /> {BY[b].label}</label>)}</div></fieldset>
      </div>
      {!!data?.items.length && <div className="flex flex-wrap items-center gap-2 mb-3">
        <Button disabled={!off.size} onClick={() => setOff(new Set())}><CheckSquare size={14} /> Check all</Button>
        <Button disabled={!chosen.length} onClick={() => setOff(new Set(data.items.map(m => m.id)))}><Square size={14} /> Uncheck all</Button></div>}
      <div role="status">{msg && <p className="mb-3 text-sm">{msg} <Link to="/queue" className="text-accent underline">Open the queue</Link></p>}</div>
      {notice}
      {!!chosen.length && <p className="mb-3 text-sm">Chosen: <b>{chosen.length}</b> of {data?.items.length} · {bytes(sum(chosen, m => m.size_bytes))} → about {bytes(sum(chosen, m => m.est_size_bytes))} · <span className="text-good">saves about {bytes(sum(chosen, m => m.size_bytes - m.est_size_bytes))}</span></p>}
      {data?.needs_approval && !!chosen.length && <p className="mb-3 text-xs text-muted">In libraries set to manual approval, finished videos are saved next to the originals and wait on the Review page. {keepOriginals ? 'Space is freed once you approve them and empty the recovery folder.' : 'Approving one deletes its original and frees the space.'} If the disk gets full, processing pauses.</p>}
      {scanning && <p role="status" className="mb-3 rounded-lg border border-accent/40 bg-accent/10 px-3 py-2 text-sm">Looking through your videos: {running.reduce((n, s) => n + s.found, 0)} so far. The list grows as they are found, so wait until this is done before converting everything.</p>}
      {data && !scanning && !data.items.length && <Empty>Nothing here needs converting. Add a library and scan it, or try another profile.</Empty>}
      <div className="space-y-2">
        {groups.map(([name, list]) => {
          const on = list.filter(m => !off.has(m.id)).length
          const isOpen = open.has(name)
          return (
            <section key={name} className="rounded-lg border border-line bg-panel">
              <div className="flex items-center gap-3 px-3 py-2.5">
                <GroupBox label={`Choose all: ${name}`} state={on === list.length ? 'all' : on ? 'some' : 'none'} onChange={() => flip(list.map(m => m.id), on < list.length)} />
                <button type="button" aria-expanded={isOpen} onClick={() => setOpen(toggle(open, name))} className="flex-1 min-w-0 flex flex-wrap items-center gap-x-3 gap-y-1 text-left text-sm">
                  <span className="font-medium inline-flex items-center gap-1">{isOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />} {name}</span>
                  <span className="text-muted">{on === list.length ? list.length : `${on} of ${list.length}`} {list.length === 1 ? 'video' : 'videos'}</span>
                  <span className="text-muted md:ml-auto tabular-nums">{bytes(sum(list, m => m.size_bytes))}</span>
                  <span className="text-good tabular-nums">saves about {bytes(sum(list, m => m.size_bytes - m.est_size_bytes))}</span>
                </button>
              </div>
              {isOpen && <ul className="border-t border-line text-sm">
                <li aria-hidden className={`${ROW} hidden md:grid px-3 py-1.5 text-xs uppercase tracking-wide text-muted border-b border-line`}>
                  <span className="w-[13px]" /><span>Title</span><span>Video</span><span>Audio</span><span className="text-right">Size</span></li>
                {list.slice(0, SHOWN).map(m => { const a = formatAudioSummary(m.audio_codecs)
                  return <li key={m.id} className="border-b border-line last:border-b-0">
                  <label className={`${ROW} px-3 py-1.5 hover:bg-panel2`}><input type="checkbox" checked={!off.has(m.id)} onChange={() => setOff(toggle(off, m.id))} />
                    <span className="min-w-0 truncate" title={m.path}>{mediaName(m)}{!m.series && m.year ? <span className="text-muted"> ({m.year})</span> : null}</span>
                    <span className="hidden md:block whitespace-nowrap leading-tight">{formatResolution(m.resolution)}{m.hdr ? <span className="ml-1.5 text-warn text-xs">{m.hdr}</span> : null}
                      <span className="block text-xs text-muted">{formatCodec(m.video_codec)}</span></span>
                    <span className="hidden md:block min-w-0 truncate text-muted" title={a.full !== a.short ? `Audio tracks: ${a.full}` : undefined}>{a.short}</span>
                    <span className="text-right whitespace-nowrap tabular-nums leading-tight">{bytes(m.size_bytes)}<span className="block text-xs text-muted">→ {bytes(m.est_size_bytes)}</span></span></label></li> })}
                {list.length > SHOWN && <li className="px-3 py-2 text-muted">And {list.length - SHOWN} smaller ones. The box at the top of the group covers them too.</li>}
              </ul>}
            </section>)
        })}
      </div>
      {!!left.length && <section className="mt-5 text-sm"><h2 className="font-medium">Left out: {left.reduce((n, [, c]) => n + c, 0)}</h2>
        <ul className="mt-1.5 space-y-1 text-muted">{left.map(([k, n]) => <li key={k}><span className="text-fg">{n} · {LEFT[k]?.label ?? k}.</span> {LEFT[k]?.help}</li>)}</ul></section>}
    </Page>
  )
}
