import { Captions, LoaderCircle, Search, X } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, mediaName, type OpenSubtitles, type SubtitleGroup, type Subtitle, type SubtitleOverview as Overview, type SubtitleSource } from '../api'
import SubtitleProgress from './SubtitleProgress'
import { Badge, Bar, Busy, Button, Empty, ErrorNote } from './ui'
import { useLanguages, useMyLanguages, usePoll } from './hooks'
import { left, STEP } from './progressText'

const GROUPS: { id: SubtitleGroup; label: (l: string) => string; about: (l: string) => string; empty: (l: string) => string }[] = [
  { id: 'picture', label: () => 'Only picture subtitles', about: l => `The ${l} subtitles are pictures, so Plex may have to convert the whole video while you watch. A text subtitle avoids that.`, empty: l => `No video has only picture subtitles in ${l}.` },
  { id: 'missing', label: l => `No ${l} subtitles`, about: l => `No full ${l} subtitle inside the video or next to it.`, empty: l => `Every video has ${l} subtitles.` },
  { id: 'unchecked', label: () => 'Timing not checked', about: () => 'Text subtitles that were not compared with the speech yet, or did not pass.', empty: () => 'Every text subtitle was checked.' },
  { id: 'synced', label: () => 'Checked', about: () => 'Text subtitles that match the speech, or that you decided to leave as they are.', empty: () => 'Nothing was checked yet. Start with Timing not checked.' },
]
const STATE = { ready: null, busy: ['syncing', 'In progress'], waiting: ['not_found', 'Waiting'], tried: ['not_found', 'Searched before'], attention: ['needs_review', 'Needs attention'] } as const
const PAGE = 100
const videos = (n: number) => `${n.toLocaleString()} ${n === 1 ? 'video' : 'videos'}`

const percent = (part: number) => `${Math.round(part * 100)}%`
const nameOf = (s: Subtitle) => mediaName({ ...s, title: s.media_title, path: s.media_path })

/** A search for many videos: how far all of them are, and the one that is being worked on. */
export function Searching({ b, now, onStop }: { b: NonNullable<Overview['bulk']>; now: Subtitle | null; onStop: () => void }) {
  const p = now?.progress
  return <div role="status" className="rounded-lg border-2 border-accent bg-accent/15 p-4">
    <div className="flex flex-wrap items-center gap-2.5 text-base font-semibold text-accent"><LoaderCircle size={18} className="shrink-0 animate-spin motion-reduce:animate-none" />
      <span className="flex-1">{b.stopped ? 'Stopping after this video' : 'Finding subtitles'}</span>
      <span className="tabular-nums">{b.done.toLocaleString()} of {b.total.toLocaleString()}</span>
      {!b.stopped && <Button title="Finishes the current video and drops the rest" onClick={onStop}><X size={14} /> Stop</Button>}</div>
    {b.stopped ? <p className="mt-2 text-sm">{b.stopped} The others are not searched now.</p>
      : <><div className="mt-3"><Bar value={b.done + (p?.part ?? 0)} max={b.total} /></div>
        <p className="mt-2 text-sm">{videos(b.done)} done, {b.saved.toLocaleString()} found</p></>}
    {b.left_out.map(t => <p key={t} className="mt-1 text-sm text-warn break-words">Not asked any more: {t}</p>)}
    <div className="mt-3 border-t border-accent/40 pt-3 text-sm">
      <div className="flex gap-3"><span className="min-w-0 flex-1 truncate"><span className="text-muted">Now:</span> <b className="font-semibold">{now ? nameOf(now) : 'the next video'}</b></span>
        {p?.part != null && <b className="font-semibold tabular-nums">{percent(p.part)}</b>}</div>
      <div className="mt-2">{p?.part != null ? <Bar value={p.part} max={1} /> : <Busy />}</div>
      <p className="mt-2">{STEP[p?.step ?? 'starting']}{p?.eta_s ? <span className="text-muted"> · {left(p.eta_s)}</span> : null}</p></div>
  </div>
}

/** What the library has in the user's language, with a way to act on each video or on all of them. */
export default function SubtitleOverview({ onFind, refreshKey }: { onFind: (id: number) => void; refreshKey: unknown }) {
  const [group, setGroup] = useState<SubtitleGroup | null>(null)
  const [limit, setLimit] = useState(PAGE)
  const [err, setErr] = useState<string | null>(null)
  const [asking, setAsking] = useState(false)
  const [chosen, setChosen] = useState('')
  const [active, setActive] = useState(false)
  const { data, error, refresh } = usePoll(() => api.get<Overview>(`/api/subtitles/overview?limit=${limit}${group ? `&group=${group}` : ''}${chosen ? `&language=${chosen}` : ''}`), active ? 1500 : 3000, [group, limit, refreshKey, chosen],
    result => setActive(!!result.now || !!result.bulk?.running))
  const languages = useLanguages()
  const mine = useMyLanguages().data?.subtitle_languages ?? []
  const { data: sources } = usePoll(() => api.get<SubtitleSource[]>('/api/subtitle-sources'), 10000)
  const act = (p: Promise<unknown>) => p.then(() => { setErr(null); refresh() }).catch(e => setErr(String(e.message)))
  if (!data) return <ErrorNote error={error} />
  if (!data.total) return <Empty>No movies or episodes were scanned yet. <Link to="/libraries" className="text-accent underline">Add a library</Link> first.</Empty>

  const language = languages?.find(l => l.code === data.language)?.name ?? '…'
  const shown = GROUPS.find(g => g.id === data.group)!
  const { count, ready } = data.groups[shown.id]
  const finds = shown.id === 'picture' || shown.id === 'missing'
  const usable = sources?.filter(s => s.enabled && s.ready) ?? []
  const b = data.bulk
  return <div className="space-y-4">
    <ErrorNote error={error ?? err} />
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm">
      {mine.length > 1 ? <label className="inline-flex items-center gap-2"><span className="text-muted">Language</span>
        <select className="inp" value={data.language} onChange={e => { setChosen(e.target.value); setGroup(null); setLimit(PAGE) }}>
          {mine.map(c => <option key={c} value={c}>{languages?.find(l => l.code === c)?.name ?? c}</option>)}</select></label>
        : <span><span className="text-muted">Language:</span> {language}</span>}
      <Link to="/settings#subtitle-sources" className="text-accent underline">Change my languages</Link></div>
    {sources && !usable.length && <p className="rounded-lg border border-warn/40 bg-warn/10 px-3 py-2 text-sm">Finding subtitles needs a source first. Connect Plex, or set up a subtitle site, in <Link to="/settings#subtitle-sources" className="text-accent underline">Settings</Link>. Checking the timing works without one.</p>}
    {b?.running ? <Searching b={b} now={data.now} onStop={() => act(api.post('/api/subtitles/cancel'))} />
      : data.now && <SubtitleProgress s={data.now} title={`Checking: ${nameOf(data.now)}`} />}
    {b && !b.running && (b.stopped || b.total > 0) && <div role="status" className="rounded-lg border border-line bg-panel px-3 py-2.5 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-2"><span>{b.stopped ? 'The last search for many videos stopped early' : 'The last search for many videos is finished'}: {b.done.toLocaleString()} of {videos(b.total)} done, {b.saved.toLocaleString()} found</span>
        </div>
      {b.stopped ? <p className="mt-1 text-warn break-words">{b.stopped} {b.done < b.total && `${videos(b.total - b.done)} ${b.total - b.done === 1 ? 'was' : 'were'} not searched. To go on, press Find text subtitles for all again.`}</p>
        : b.left_out.map(t => <p key={t} className="mt-1 text-warn break-words">Not asked any more: {t}</p>)}
    </div>}
    <div className="grid grid-cols-2 lg:grid-cols-4 gap-3" role="group" aria-label="Show videos">
      {GROUPS.map(g => <button key={g.id} type="button" aria-pressed={g.id === shown.id} onClick={() => { setGroup(g.id); setLimit(PAGE) }}
        className={`rounded-lg border p-3 text-left ${g.id === shown.id ? 'border-accent bg-accent/10' : 'border-line bg-panel hover:bg-panel2'}`}>
        <span className="block text-2xl font-semibold tabular-nums">{data.groups[g.id].count.toLocaleString()}</span>
        <span className="block text-sm text-muted">{g.label(language)}</span></button>)}
    </div>
    <section className="rounded-lg border border-line bg-panel">
      <div className="flex flex-wrap items-center justify-between gap-3 px-3 py-2.5 border-b border-line">
        <p className="text-sm text-muted flex-1 min-w-64">{shown.about(language)}</p>
        {finds && ready > 1 && <Button kind="primary" disabled={!usable.length || b?.running} title={usable.length ? undefined : 'Set up a source in Settings first'} onClick={() => setAsking(true)}><Search size={14} /> Find text subtitles for all {ready.toLocaleString()}</Button>}
        {shown.id === 'unchecked' && ready > 1 && <Button kind="primary" onClick={() => act(api.post('/api/subtitles/sync-all', { language: data.language }))}><Captions size={14} /> Check timing of all {ready.toLocaleString()}</Button>}
      </div>
      {!data.items.length ? <Empty>{shown.empty(language)}</Empty> : <ul className="divide-y divide-line">
        {data.items.map(m => {
          const s = STATE[m.state], busy = m.state === 'busy' || m.state === 'waiting'
          return <li key={m.id} className="flex items-center gap-3 px-3 py-2">
            <span className="flex-1 min-w-0 truncate text-sm" title={m.path}>{mediaName(m)}{m.year && !m.series ? <span className="text-muted"> ({m.year})</span> : null}
              {m.results?.map(r => <span key={r} className="block truncate text-xs text-muted" title={r}>{r}</span>)}</span>
            {s && <Badge status={s[0]} label={m.state === 'busy' && data.now?.media_id === m.id && data.now.progress?.part != null ? `${s[1]} ${percent(data.now.progress.part)}` : s[1]} />}
            {shown.id === 'unchecked'
              ? <Button disabled={busy} title="Compare the subtitles with the speech" onClick={() => act(api.post('/api/subtitles/sync', { media_ids: [m.id], language: data.language }))}><Captions size={14} /> Check timing</Button>
              : <Button disabled={busy} title="Look for a text subtitle online" onClick={() => onFind(m.id)}><Search size={14} /> Find subtitles</Button>}
          </li>
        })}
      </ul>}
      {count > data.items.length && <div className="p-3 text-center border-t border-line"><Button onClick={() => setLimit(l => Math.min(5000, l + PAGE))}>Show more ({data.items.length} of {count.toLocaleString()})</Button></div>}
    </section>
    {asking && finds && <FindAll group={shown.id as 'picture' | 'missing'} count={ready} language={language} code={data.language} sources={usable} onClose={started => { setAsking(false); if (started) refresh() }} />}
  </div>
}

/** Asks before a search for many videos: a group of the library, or the videos about to be converted (``ids``). */
export function FindAll({ group, ids, count, language, code, sources, onClose }: {
  group?: 'picture' | 'missing'; ids?: number[]; count: number; language: string; code: string; sources: SubtitleSource[]
  onClose: (started?: boolean) => void
}) {
  const ref = useRef<HTMLDialogElement>(null)
  const [source, setSource] = useState('')
  const [embed, setEmbed] = useState(!!ids)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const { data: account } = usePoll(() => api.get<OpenSubtitles>('/api/integrations/opensubtitles'), 0)
  useEffect(() => { ref.current?.showModal() }, [])
  const uses = (id: string) => sources.some(s => s.id === id) && ['', id].includes(source)
  const left = account?.quota?.remaining
  const start = () => {
    setBusy(true)
    api.post('/api/subtitles/find-all', { ...(ids ? { media_ids: ids } : { group }), source: source || undefined, embed, language: code })
      .then(() => onClose(true)).catch(e => { setErr(String(e.message)); setBusy(false) })
  }
  return <dialog ref={ref} aria-labelledby="find-all-title" onCancel={e => { e.preventDefault(); onClose() }}
    className="m-auto w-[min(34rem,calc(100vw-1.5rem))] rounded-xl border border-line bg-panel text-fg p-5 text-sm backdrop:bg-black/60">
    <h2 id="find-all-title" className="text-lg font-semibold">Find {language} subtitles for {videos(count)}</h2>
    <ul className="my-3 list-disc ml-5 space-y-1 text-muted">
      <li>For each video the best few matches are tried. One that matches the speech is saved as a new file next to the video.</li>
      <li>Your videos and the subtitles you have are not changed.</li>
      <li>Videos are done one after the other, so a long list can take many hours. You can stop at any time.</li>
      {uses('opensubtitles') && <li>OpenSubtitles limits downloads per day{left != null ? `; you have ${left} left today` : ''}. When they are used up, it is not asked any more.</li>}
      {uses('plex') && <li>Plex is experimental. Each subtitle is briefly added in Plex and taken out again.</li>}
    </ul>
    <ErrorNote error={err} />
    <label className="flex flex-col gap-1"><span className="text-xs text-muted">Where to look</span>
      <select className="inp" value={source} disabled={busy} onChange={e => setSource(e.target.value)}><option value="">All sources</option>
        {sources.map(s => <option key={s.id} value={s.id}>{s.name}{s.id === 'plex' ? ' (experimental)' : ''}</option>)}</select></label>
    <label className="mt-3 flex items-start gap-2"><input type="checkbox" className="mt-1" checked={embed} disabled={busy} onChange={e => setEmbed(e.target.checked)} />
      <span>Also add them as tracks inside the movies<span className="block text-xs text-muted">{ids ? 'A subtitle found before its movie is converted goes into the new file. Movies converted earlier get it the next time.' : 'This happens the next time you convert each one to MKV.'}</span></span></label>
    <div className="mt-5 flex justify-end gap-2"><Button onClick={() => onClose()}>Cancel</Button><Button kind="primary" disabled={busy} onClick={start}>Start</Button></div>
  </dialog>
}
