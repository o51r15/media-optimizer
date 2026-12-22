import { Check, FilePlus, Search, TriangleAlert } from 'lucide-react'
import { type ReactNode, useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, bytes, type Codec, FORMAT_HELP, type MediaDetail, type Profile, type Subtitle } from '../api'
import AddSubtitleFile from './AddSubtitleFile'
import ConfirmDialog from './ConfirmDialog'
import CustomSettings from './CustomSettings'
import FindForMany from './FindForMany'
import FindSubtitles from './FindSubtitles'
import SubtitleProgress from './SubtitleProgress'
import SubtitleTracks, { type Gone, Removal, SubtitlePicker, type TrackInfo, type TrackMode } from './SubtitleTracks'
import { Button } from './ui'
import { type Draft, SCALE, toDraft } from './profileSettings'
import { WORKING } from './progressText'
import { languageNames } from './languages'
import { useKeepOriginals, usePoll } from './hooks'

export type Wanted = { media_ids?: number[]; series?: string; only_eligible?: boolean }
export type Choices = { custom?: Draft; profile?: string; codec?: string; hardware?: string; check_subtitles?: boolean
  subtitle_tracks?: TrackMode | 'choose'; keep_tracks?: number[]; remove_last?: boolean }
type SubsKind = 'picture' | 'styled' | 'text' | 'none'
type Lib = { adds_subtitles: boolean; subtitle_tracks: 'keep' | 'text' | 'languages'; name: string; protection_mode: string; profile: string; profile_name: string; description: string
  example: { original: string; converted: string } | null; codec: Codec | null; hardware: string; card_works: boolean; uses: 'cpu' | 'gpu'; quality: number | null; max_height: number | null; max_width: number | null; encoder: string; scale: string }
type Preview = { single_id?: number | null; ids: number[]; little_ids: number[]; blocked: { reason: string; count: number }[]; size_bytes: number; est_size_bytes: number
  little_size_bytes: number; little_est_size_bytes: number; dynamic_hdr: { kept: number; lost: { reason: string; count: number }[]; name: string | null; checked: boolean }; total: number; hdr: number; uhd_hdr: number; subtitles: Partial<Record<SubsKind, number>>; little_subtitles: Partial<Record<SubsKind, number>>; opensubtitles: boolean; tracks: TrackInfo; seconds: number | null; libraries: Lib[] }

const ORIGINALS: Record<string, string> = {
  manual_approval: 'Nothing is replaced until you approve the new file on the Review page. Then the original is deleted.',
  manual_keep: 'Nothing is replaced until you approve the new file on the Review page. Then the original moves to a recovery folder.',
  auto_recovery: 'The new file is checked and then takes the original\'s place. The original moves to a recovery folder.',
  auto_replace: 'The new file is checked and then replaces the original. The original is deleted, and there is no way back.',
  separate_output: 'Both files are kept.',
  dry_run: 'Your videos are not changed. The new file stays in the app\'s working folder, only to show what would be saved.',
}
const HARDWARE = {
  auto: ['Automatic', 'Uses the graphics card when it passed the test, and otherwise the processor.'],
  gpu: ['Graphics card', 'Much faster. Files are a bit larger for the same quality.'],
  cpu: ['Processor', 'Slow, often hours for one movie. Best quality for the file size.'],
} as const
const CUSTOM = '(custom)'
const SUBS: [SubsKind, string][] = [['picture', 'with only picture subtitles'], ['styled', 'with only styled subtitles'], ['text', 'with text subtitles'], ['none', 'without subtitles']]
type Hardware = keyof typeof HARDWARE
const REMEMBER = 'convert-hardware'
const remembered = (): Hardware | '' => { try { const v = localStorage.getItem(REMEMBER); return v && v in HARDWARE ? v as Hardware : '' } catch { return '' } }
const time = (s: number) => s < 90 ? 'a minute' : s < 5400 ? `${Math.round(s / 60)} minutes` : `${(s / 3600).toFixed(s < 36000 ? 1 : 0)} hours`
const videos = (n: number) => `${n} ${n === 1 ? 'video' : 'videos'}`

const More = ({ label, children }: { label: string; children: ReactNode }) => <details className="mt-1 text-xs text-muted">
  <summary className="w-fit cursor-pointer hover:text-fg">{label}</summary><div className="mt-1">{children}</div></details>

/** What the chosen format and device do with HDR, so that nobody loses something they did not know they had. */
function HdrNote({ data, format, loading }: { data: Preview; format: string | null; loading: boolean }) {
  const { kept, lost, name, checked } = data.dynamic_hdr
  const one = data.total === 1
  const some = name ?? 'Dolby Vision'
  const lines: [boolean, string, string][] = []  // kept, what, explanation
  if (!data.hdr) return one ? <p className="text-xs text-muted">This video has no HDR, so there is no HDR to lose.</p> : null
  if (format === 'h264') lines.push([false, one ? name ? `HDR, ${name.replace(' and ', ', ')}` : 'HDR' : `HDR in ${videos(data.hdr)}`, `H.264 cannot keep it, so the app will not convert ${one ? 'this video' : 'those'} this way. Choose H.265.`])
  else {
    for (const l of lost) lines.push([false, one ? some : `Dolby Vision in ${videos(l.count)}`, `${l.reason[0].toUpperCase()}${l.reason.slice(1)}.`])
    if (kept) lines.push([true, one ? `HDR, ${some.replace(' and ', ', ')}` : `Dolby Vision in ${videos(kept)}`, one ? '' : 'HDR10+ too, where there is any.'])
    if (!one || !kept) lines.push([true, one ? 'HDR' : `HDR in ${videos(data.hdr)}`, one && checked && !lost.length ? 'This video has no Dolby Vision or HDR10+.' : ''])
  }
  return <ul role="status" className={`rounded-lg border border-line p-2.5 space-y-1 ${loading ? 'opacity-50' : ''}`}>
    {lines.map(([ok, what, why]) => <li key={what + why} className="flex items-start gap-2">
      {ok ? <Check size={16} className="mt-0.5 shrink-0 text-good" /> : <TriangleAlert size={16} className="mt-0.5 shrink-0 text-warn" />}
      <span><b className={`font-medium ${ok ? 'text-good' : 'text-warn'}`}>{ok ? 'Will be kept' : 'Will be lost'}: {what}.</b>{why && <span className="text-muted"> {why}</span>}</span></li>)}
  </ul>
}

/** A few choices side by side, with the explanation of the chosen one only. */
/** One numbered way to get subtitles, in a box of its own. */
function Option({ n, title, hint, children }: { n: number; title: string; hint: string; children: ReactNode }) {
  return <section className="rounded-lg border-2 border-line-strong bg-panel2/40 p-4">
    <div className="flex items-start gap-3 mb-3">
      <span aria-hidden className="grid size-7 shrink-0 place-items-center rounded-full bg-accent text-sm font-semibold text-white">{n}</span>
      <div><h4 className="text-base font-semibold"><span className="sr-only">Option {n}: </span>{title}</h4><p className="text-sm text-muted">{hint}</p></div></div>
    {children}</section>
}

function OneOf<T extends string>({ name, title, value, onPick, of }: { name: string; title: string; value: T | null; onPick: (v: T) => void; of: [T, string, string][] }) {
  return <fieldset><legend className="font-medium mb-1">{title}</legend>
    <div className="flex rounded-lg border border-line p-0.5">{of.map(([v, label, hint]) => <label key={v} title={hint}
      className={`flex-1 cursor-pointer rounded-md px-2 py-1.5 text-center whitespace-nowrap has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-accent ${value === v ? 'bg-accent/15 text-accent' : 'text-muted hover:bg-panel2 hover:text-fg'}`}>
      <input type="radio" name={name} className="sr-only" checked={value === v} onChange={() => onPick(v)} />{label}</label>)}</div>
    <p className="mt-1.5 text-xs text-muted">{of.find(([v]) => v === value)?.[2]}</p></fieldset>
}

/** Asks before anything is converted: which quality and format, and what happens to the files. */
export default function ConvertDialog({ wanted, initialProfile, busy, onStart, onClose }: {
  wanted: Wanted; initialProfile: string; busy: boolean; onStart: (body: Wanted, choices: Choices) => void; onClose: () => void
}) {
  const ref = useRef<HTMLDialogElement>(null)
  const [profile, setProfile] = useState(initialProfile)
  const [codec, setCodec] = useState<Codec | ''>('')
  const [hardware, setHardware] = useState<Hardware | ''>(remembered)
  const [custom, setCustom] = useState<Draft | null>(null)
  const [checkSubs, setCheckSubs] = useState(true)
  const [little, setLittle] = useState(false)
  const [tracks, setTracks] = useState<TrackMode | ''>('')
  const [selection, setSelection] = useState<{ id: number; tracks: number[] } | null>(null)
  const keep = selection?.tracks ?? null
  const [asking, setAsking] = useState(false)
  const [searching, setSearching] = useState(false)  // subtitles are being found for several movies
  const [finding, setFinding] = useState(false)
  const [adding, setAdding] = useState(false)
  const [watching, setWatching] = useState<number[]>([])  // subtitles whose check was seen running here
  const [detail, setMovie] = useState<MediaDetail | null>(null)
  const [data, setData] = useState<Preview | null>(null)
  const request = useMemo(() => {
    const choices = custom ? { custom } : { profile: profile || undefined, codec: codec || undefined, hardware: hardware || undefined }
    if (selection) return { media_ids: [selection.id], ...choices, subtitle_tracks: 'choose', keep_tracks: selection.tracks }
    return { ...wanted, ...choices, subtitle_tracks: tracks || 'auto' }
  }, [wanted, profile, codec, hardware, custom, tracks, selection])
  const [loaded, setLoaded] = useState<typeof request | null>(null)
  const loading = loaded !== request
  const [embedError, setEmbedError] = useState<string | null>(null)
  const [embedding, setEmbedding] = useState(false)
  const [problem, setError] = useState<string | null>(null)
  const error = loading ? null : problem
  const { data: profiles } = usePoll(() => api.get<Profile[]>('/api/profiles'), 0)
  useEffect(() => { ref.current?.showModal() }, [])
  useEffect(() => {
    let old = false
    const wait = setTimeout(() => api.post<Preview>('/api/queue/preview', request)
      .then(d => { if (!old) { setData(d); setLoaded(request); setError(null) } })
      .catch(e => { if (!old) { if (!custom) setData(null); setLoaded(request); setError((e as Error).message) } }), custom ? 300 : 0)
    return () => { old = true; clearTimeout(wait) }
  }, [request, custom])
  const every = data ? [...data.ids, ...data.little_ids] : []
  const only = selection?.id ?? data?.single_id ?? (wanted.media_ids?.length === 1 ? wanted.media_ids[0] : every.length === 1 ? every[0] : null)
  useEffect(() => {
    let old = false
    if (only !== null) api.get<MediaDetail>(`/api/media/${only}`).then(d => { if (!old) setMovie(d) }).catch(() => {})
    return () => { old = true }
  }, [only])

  const movie = detail?.id === only ? detail : null
  const working = (s: Subtitle) => s.kind === 'sidecar' && s.is_text && s.size_bytes === null && WORKING.includes(s.status)
  const { data: nextTo, refresh: refreshBeside } = usePoll(
    () => only === null ? Promise.resolve([]) : api.get<Subtitle[]>(`/api/media/${only}/subtitles`),
    watching.length ? 1500 : 0, [only, finding, adding], result => {
      const ids = result.filter(working).map(s => s.id)
      if (ids.length) setWatching(previous => [...new Set([...previous, ...ids])])
    })
  const pending = nextTo?.filter(working) ?? []
  const missed = nextTo?.filter(s => watching.includes(s.id) && s.size_bytes === null && !WORKING.includes(s.status)) ?? []

  const libs = data?.libraries ?? []
  const own = new Set(libs.map(l => l.profile))
  const one = profile || (own.size === 1 ? libs[0].profile : '')  // the profile that applies to every video
  const shown = profiles?.find(p => p.key === one)
  const formats = new Set(libs.map(l => l.codec))
  const format = codec || (formats.size === 1 ? libs[0].codec : null)
  const card = !!libs.length && libs.every(l => l.card_works)
  const set = new Set(libs.map(l => l.hardware))
  const chosen = hardware || (set.size === 1 ? libs[0].hardware : 'auto')
  const uses = chosen === 'gpu' && !card ? 'auto' : chosen
  const pick = (h: Hardware) => { setHardware(h); try { localStorage.setItem(REMEMBER, h) } catch { /* only a convenience */ } }
  const startCustom = () => {  // from what is chosen now
    const base = toDraft((shown ?? profiles?.find(p => p.key === 'balanced') ?? {}) as Record<string, unknown>)
    const c = (format ?? base.codec) as Draft['codec']
    const l = libs[0]
    const same = l?.codec === c && l.quality !== null
    const usual = { quality: SCALE[c].cpu[0], hw_quality: SCALE[c].gpu[0] }
    const gpu = l?.uses === 'gpu' && same
    const depth = c === 'h264' ? 8 : base.codec === 'h264' ? 10 : base.bit_depth
    setCustom({ ...base, ...(c === base.codec ? {} : usual), ...(same ? { [gpu ? 'hw_quality' : 'quality']: l.quality! } : {}),
      name: 'Custom', description: '', codec: c, encoder: gpu ? l.encoder : 'cpu', bit_depth: depth, hdr: depth === 10 ? 'keep' : 'skip' })
  }
  const ids = data ? [...data.ids, ...(little ? data.little_ids : [])] : []
  const from = data ? data.size_bytes + (little ? data.little_size_bytes : 0) : 0
  const to = data ? data.est_size_bytes + (little ? data.little_est_size_bytes : 0) : 0
  const settings = [...new Set(libs.map(l => `${l.codec ? FORMAT_HELP[l.codec].name : ''}, quality ${l.scale} ${l.quality}`))]
  const slow = libs.some(l => l.uses === 'cpu')
  const heights = [...new Set(libs.map(l => l.max_height))]
  const width = custom && !custom.max_height ? custom.max_width : null
  const subs = (k: SubsKind) => (data?.subtitles[k] ?? 0) + (little ? data?.little_subtitles[k] ?? 0 : 0)
  const kinds = SUBS.filter(([k]) => subs(k))
  const canAdd = libs.some(l => l.adds_subtitles)
  const modes = [...new Set(libs.map(l => l.protection_mode))]
  const keepOriginals = useKeepOriginals()
  const gone: Gone = modes.includes('auto_replace') ? 'converting' : modes.includes('manual_approval') && keepOriginals === false ? 'approve' : null
  const own2 = new Set(libs.map(l => l.subtitle_tracks))
  const list = movie?.probe?.subtitles ?? []
  const mode: TrackMode | '' = (tracks !== 'auto' && tracks) || (data?.tracks.auto ? 'auto' : own2.size === 1 ? libs[0].subtitle_tracks : '')
  const usual = data?.tracks.kept ?? []
  const kept = keep ?? usual  // what the app would keep by itself, until something is ticked by hand
  const removed = only !== null ? list.length - kept.length : data?.tracks.removed ?? 0
  const beside = nextTo?.filter(s => s.kind === 'sidecar' && s.is_text && s.size_bytes !== null) ?? []
  const loses = keep && list.some((_, i) => !keep.includes(i)) ? <Removal list={list} keep={kept} added={canAdd ? beside.filter(f => f.embed) : []} originalDeleted={gone} /> : null
  const embed = (files: Subtitle[], on: boolean) => {
    setEmbedding(true)
    setEmbedError(null)
    Promise.all(files.filter(f => !!f.embed !== on).map(f => api.put(`/api/subtitles/${f.id}/embed`, { embed: on }))).then(refreshBeside).catch(e => { setEmbedError((e as Error).message); refreshBeside() }).finally(() => setEmbedding(false))
  }
  const start = (confirmed = false) => onStart({ media_ids: ids }, { ...(custom ? { custom } : { profile: profile || undefined, codec: codec || undefined, hardware: hardware || undefined }), check_subtitles: canAdd ? checkSubs : undefined,
    ...(keep ? { subtitle_tracks: 'choose' as const, keep_tracks: keep, remove_last: confirmed && !!loses } : { subtitle_tracks: tracks || 'auto' as const }) })

  return (
    <dialog ref={ref} aria-labelledby="convert-title" onCancel={e => { e.preventDefault(); if (!busy && !asking) onClose() }}
      className={`m-auto ${custom ? 'w-[min(60rem,calc(100vw-1.5rem))]' : 'w-[min(46rem,calc(100vw-1.5rem))]'} max-h-[calc(100dvh-1.5rem)] overflow-hidden rounded-xl border border-line bg-panel text-fg p-0 backdrop:bg-black/60`}>
      <div className="flex flex-col max-h-[calc(100dvh-1.75rem)]">
        <header className="px-5 pt-5 pb-3">
          <h2 id="convert-title" className="text-2xl font-semibold">How should these be converted?</h2>
          <p className="mt-1 text-sm text-muted">Nothing starts until you press Start converting.</p>
        </header>
        <div className="flex-1 overflow-auto px-5 pb-4 text-sm space-y-4">
          <div>
            <label className="flex flex-col gap-1"><span className="font-medium">Quality</span>
              <select className="inp w-full" value={custom ? CUSTOM : profile || one} disabled={!profiles || (!data && !error)} onChange={e => { if (e.target.value === CUSTOM) startCustom(); else { setCustom(null); setProfile(e.target.value) } }}>
                {!one && <option value="">Each library's own profile</option>}
                {profiles?.filter(p => p.key !== 'original').map(p => <option key={p.key} value={p.key}>{p.name}</option>)}
                <option value={CUSTOM}>Custom…</option></select></label>
            <p className="mt-1.5 text-muted">{custom ? `Your own settings for this conversion. They start from ${shown?.name ?? 'Balanced'}, and anything not shown here stays as it is there.` : shown ? shown.description : libs.map(l => `${l.name}: ${l.profile_name}`).join(' · ')}</p>
          </div>
          {custom ? <CustomSettings d={custom} set={c => setCustom(v => v && { ...v, ...c })} total={data?.total ?? 0} hdr={data?.hdr ?? 0} uhdHdr={data?.uhd_hdr ?? 0} movie={movie} /> : <>
          <div className="grid gap-4 sm:grid-cols-2">
          <OneOf name="format" title="Format" value={format} onPick={setCodec} of={(Object.keys(FORMAT_HELP) as Codec[]).map(c => [c, FORMAT_HELP[c].name, FORMAT_HELP[c].hint])} />
          <div><OneOf name="hardware" title="Convert with" value={uses as Hardware} onPick={pick} of={(Object.keys(HARDWARE) as Hardware[]).filter(h => h !== 'gpu' || card).map(h => [h, HARDWARE[h][0], HARDWARE[h][1]])} />
            {!!libs.length && !card && <p className="mt-1.5 text-xs text-muted">If you have a graphics card, run the graphics test on the Settings page to use it. It has not passed for this format yet.</p>}</div></div></>}
          {data && <HdrNote data={data} format={custom ? custom.codec : format} loading={loading} />}
          <div role="status" aria-busy={loading} className={`space-y-3 ${loading && data ? 'opacity-50' : ''}`}>
            {error && <p className="text-bad">{error}</p>}
            {embedError && <p role="alert" className="text-bad">{embedError}</p>}
            {!data && !error && <p className="text-muted">Working it out…</p>}
            {data && <>
              <div className="rounded-lg border border-line p-3 space-y-1">
                <p><b>{videos(ids.length)}</b>{!!ids.length && <> · {bytes(from)} → about {bytes(to)}{from > to && <> · <span className="text-good">saves about {bytes(from - to)}</span></>}</>}</p>
                {data.seconds && !little ? <p className="text-muted">Takes about {time(data.seconds)}, plus checking and copying.</p> : null}
                {!!libs.length && <More label="Details">{settings.join(' or ')} (a lower number is better quality). {width ? `Pictures wider than ${width} pixels are made smaller.` : heights.length === 1 && !heights[0] ? 'The picture size stays the same.' : `${heights.length > 1 ? 'In some libraries, pictures' : 'Pictures'} larger than ${heights.filter(Boolean).join('p or ')}p are made smaller.`} {slow ? 'Uses the processor.' : 'Uses your graphics card.'}{data.seconds && !little ? ' The time is based on earlier conversions on this computer.' : ''}</More>}
              </div>
              {data.blocked.filter(b => !(data.total === 1 && b.reason.startsWith('HDR video: H.264'))).map(b => <p key={b.reason} className="text-warn">Left out, {videos(b.count)}: {b.reason}.</p>)}
              {!!data.little_ids.length && <div className="text-warn"><p>{videos(data.little_ids.length)} may stay the same size or get larger. You can include them and review the verified result.</p>
                <label className="mt-1.5 flex items-center gap-2 text-fg"><input type="checkbox" checked={little} onChange={e => setLittle(e.target.checked)} /> Try anyway, this is only an estimate</label></div>}
              {(!!ids.length || only !== null) && <div className="border-t-4 border-line-strong pt-5">
                <h3 className="text-xl font-semibold">Subtitles</h3>
                {only !== null ? movie && <div className="mt-3 space-y-4" id="subtitle-choices">
                  <Option n={1} title="Choose from the subtitles you have" hint="In the movie, and files next to it. What is ticked goes into the new file.">
                    {list.length + beside.length > 0
                      ? <SubtitlePicker info={data.tracks} list={list} files={beside} keep={kept} onKeep={tracks => setSelection({ id: only, tracks })} onEmbed={embed} canAdd={canAdd} originalDeleted={gone} coming={canAdd && pending.some(s => s.embed)} />
                      : <p className="text-muted">This movie has no subtitles.</p>}</Option>
                  <Option n={2} title="Add a text subtitle" hint={`${subs('picture') + subs('none') > 0 ? 'This movie has no text subtitle in your language. ' : ''}Look for one online, or use a file you already have. Do this before you start.`}>
                    <div className="flex flex-wrap gap-2"><Button kind="soft" onClick={() => setFinding(true)}><Search size={14} /> Find text subtitles…</Button>
                      <Button kind="soft" title="Use a subtitle file you already have" onClick={() => setAdding(true)}><FilePlus size={14} /> Add a subtitle file…</Button></div>
                    {pending.map(s => <div key={s.id} className="mt-3"><SubtitleProgress s={s} title="A text subtitle is being checked">{!canAdd ? 'It is saved next to the movie when it fits.' : s.embed ? 'It appears in the list above, already ticked, when it is ready. Wait for it before you start.' : 'It appears in the list above when it is ready. Tick it there if you want it in the new file.'}</SubtitleProgress></div>)}
                    {subs('picture') > 0 && <div className="mt-2"><More label="Why picture subtitles matter">They are images, not text, and many Plex apps cannot show them. While they are on, Plex has to re-encode the whole movie, which can cause buffering and works your server hard. Text subtitles avoid that.</More></div>}
                    {missed.map(s => <p key={s.id} role="status" className="mt-3 rounded-lg border border-warn/40 bg-warn/10 px-3 py-2 text-warn break-words [overflow-wrap:anywhere]">The text subtitle was not added. {s.message}</p>)}
                  </Option></div>
                  : <div className="mt-3 space-y-4" id="subtitle-choices">
                    <Option n={1} title="Keep the subtitles you have" hint="Which of the subtitle tracks already in these movies go into the new files.">
                      {subs('none') < ids.length || data.tracks.removed > 0 || data.tracks.other > 0 ? <SubtitleTracks mode={mode} info={data.tracks} onMode={setTracks} originalDeleted={gone} titled={false} />
                        : <p className="text-muted">None of these movies have subtitles.</p>}
                      <p className="mt-3 text-sm">{kinds.map(([k, label]) => `${subs(k)} ${label}`).join(' · ')}</p></Option>
                    <Option n={2} title="Add text subtitles" hint={subs('picture') + subs('none') > 0 ? `${subs('picture') + subs('none')} of these have no text subtitle. Look for them online before you start.` : 'All of these movies have text subtitles.'}>
                      {data.tracks.languages.length > 0 && <FindForMany ids={ids} count={subs('picture') + subs('none')} code={data.tracks.languages[0]} onRunning={setSearching} />}
                    </Option></div>}
                {only === null && subs('picture') > 0 && <More label="Why picture subtitles matter">They are images, not text, and many Plex apps cannot show them. While they are on, Plex has to re-encode the whole movie, which can cause buffering and works your server hard. Text subtitles avoid that.</More>}
                {canAdd ? <>
                  <label className="mt-3 flex items-start gap-2"><input type="checkbox" className="mt-1" checked={checkSubs} onChange={e => setCheckSubs(e.target.checked)} />
                    <span><span className="font-medium">Check subtitles while converting</span><span className="block text-muted">Compares text subtitles with the speech, and adds a corrected copy if one is off. Can take many minutes.</span></span></label>
                  <div className="ml-5"><More label="More about this">It looks at {languageNames(data.tracks.languages)} text subtitles that are kept or next to the movie. Your own are never changed or burned in. You can skip it on the Queue page.
                    {data.opensubtitles ? ' If there is no text version in your language, the app looks for one online and adds it only if it matches the speech.'
                      : <> To also look for missing ones online, set up a subtitle site in <Link to="/settings" className="text-accent underline">Settings</Link>. The app cannot turn pictures into text yet.</>}</More></div>
                  {libs.some(l => !l.adds_subtitles) && <p className="mt-1.5 text-warn">In some libraries the profile makes files that no subtitles can be added to, so the check is skipped there.</p>}
                </> : <p className="mt-1 text-muted">The app cannot add subtitles with this profile, because it makes MP4 files or leaves subtitles out. Choose another quality to have them checked.</p>}
              </div>}
              {modes.map(m => {
                const l = libs.filter(x => x.protection_mode === m)
                const ex = l.find(x => x.example)?.example
                const beside = m === 'manual_approval' || m === 'separate_output'
                return <div key={m} className="border-t-4 border-line-strong pt-5">
                  <h3 className="text-xl font-semibold">What happens to your files{modes.length > 1 ? ` in ${l.map(x => x.name).join(', ')}` : ''}</h3>
                  <p className="mt-1 text-muted">{m === 'manual_approval' && keepOriginals === undefined ? 'Loading original file protection…' : ORIGINALS[m === 'manual_approval' && keepOriginals ? 'manual_keep' : m]}</p>
                  {beside && ex && <More label="Where the new file goes">In the same folder as the original, for example:<span className="block mt-1 text-fg break-words [overflow-wrap:anywhere]">{ex.converted}</span></More>}</div>
              })}
            </>}
          </div>
        </div>
        <footer className="flex items-center justify-between gap-2 px-5 py-3 border-t border-line">
          <Button disabled={busy} onClick={onClose}>Back</Button>
          {custom && data && !!ids.length && <span className={`max-sm:hidden text-sm tabular-nums ${loading ? 'opacity-50' : ''}`}>{bytes(from)} → about <b>{bytes(to)}</b></span>}
          {data && !!ids.length && removed > 0 && <button type="button" className="flex-1 text-right text-xs text-muted hover:text-fg" title="Show the subtitle choices" onClick={() => document.getElementById('subtitle-choices')?.scrollIntoView({ block: 'center' })}>
            Leaves out {removed} subtitle {removed === 1 ? 'track' : 'tracks'}. <span className="text-accent underline">Change</span></button>}
          <Button kind="primary" disabled={busy || embedding || loading || !!error || !ids.length || (only !== null && !movie)} onClick={() => loses || pending.length || searching ? setAsking(true) : start()}>{busy ? 'Starting…' : 'Start converting'}</Button>
        </footer>
      </div>
      {asking && (loses || pending.length > 0 || searching) && <ConfirmDialog title={searching ? 'Subtitles are still being found' : pending.length ? 'A subtitle is still being checked' : 'Are you sure you want to remove these subtitles?'} confirmKind="danger" confirmLabel={pending.length || searching ? 'Start anyway' : 'Continue'}
        message={<>{searching && <p className="mb-3">Movies converted before their subtitle is found are made without it. You can keep this window open and start when the search is finished.</p>}{pending.length > 0 && <p className="mb-3">If you start now, the new file may be made without it. Choose Cancel to wait until it is ready.</p>}{loses}</>}
        onConfirm={() => { setAsking(false); start(true) }} onCancel={() => setAsking(false)} />}
      {adding && only !== null && <AddSubtitleFile converting={canAdd} mediaId={only} onAdded={() => setAdding(false)} onClose={() => setAdding(false)} />}
      {finding && only !== null && <FindSubtitles converting={canAdd} mediaId={only} onClose={() => setFinding(false)} />}
    </dialog>
  )
}
