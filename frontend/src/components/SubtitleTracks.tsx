import { Check, ChevronRight, TriangleAlert } from 'lucide-react'
import { useState } from 'react'
import { mediaName, type ProbeSubtitleTrack, type Subtitle } from '../api'
import { Button } from './ui'
import { name, and, languageNames } from './languages'

const FROM: Record<string, string> = { opensubtitles: 'OpenSubtitles', subsource: 'SubSource', plex: 'Plex' }
/** When the original is deleted; null if it is kept. */
export type Gone = 'converting' | 'approve' | null
const WHEN = { converting: 'after converting', approve: 'when you approve the new file' }
export type TrackMode = 'auto' | 'languages' | 'keep' | 'text'
/** What the videos of one conversion have, from /api/queue/preview. */
export type TrackInfo = { languages: string[]; limit: number; many: number; other: number; auto: number; removed: number; nothing_mine: number; mine: number[]; kept: number[]
  most: { title: string | null; series: string | null; season: number | null; episode: number | null; path: string; tracks: number; languages: number } | null }
const PICTURE = new Set(['hdmv_pgs_subtitle', 'dvd_subtitle', 'dvb_subtitle', 'xsub'])
// Older files use these codes, which browsers do not know.
const OLD: Record<string, string> = { alb: 'sq', arm: 'hy', baq: 'eu', bur: 'my', chi: 'zh', cze: 'cs', dut: 'nl', fre: 'fr', geo: 'ka', ger: 'de', gre: 'el', ice: 'is', mac: 'mk', may: 'ms', per: 'fa', rum: 'ro', slo: 'sk', wel: 'cy' }
const forced = (t: ProbeSubtitleTrack) => t.forced || /\b(forced|frc)\b/i.test(t.title ?? '')
const code = (t: ProbeSubtitleTrack) => {
  const c = (t.language || 'und').toLowerCase()
  try { return Intl.getCanonicalLocales(OLD[c] ?? c)[0] } catch { return c }
}
const tracks = (n: number) => `${n.toLocaleString()} ${n === 1 ? 'track' : 'tracks'}`

const REGIONS: Record<string, [RegExp, string][]> = {
  es: [[/\b(la|lat(in)?( am\w*)?|latino)\b/i, 'Latin America'], [/\b(es|spain|castilian|european|castellano)\b/i, 'Spain']],
  fr: [[/\b(ca|canad\w*|vfq)\b/i, 'Canada'], [/\b(fr|france|european|vff)\b/i, 'France']],
  pt: [[/\b(br|brazil\w*|brasil\w*)\b/i, 'Brazil'], [/\b(pt|portugal|european)\b/i, 'Portugal']],
  zh: [[/\b(simp\w*|chs)\b|简/i, 'Simplified'], [/\b(trad\w*|cht)\b|繁/i, 'Traditional']],
}
/** What sets a track apart from the others in its language: "Latin America · forced". */
const isPicture = (t: ProbeSubtitleTrack) => PICTURE.has(t.codec)
const about = (t: ProbeSubtitleTrack) => {
  const title = t.title ?? ''
  return [
    REGIONS[code(t)]?.find(([r]) => r.test(title))?.[1],
    forced(t) && 'forced (only foreign-language parts)',
    (t.hearing_impaired || /\b(sdh|cc|hearing.impaired)\b/i.test(title)) && 'SDH (hearing impaired)',
    (t.commentary || /\bcommentary\b/i.test(title)) && 'commentary',
    t.default && 'default',
  ].filter(Boolean).join(' · ')
}

/** "English (3 picture)", one for each language, largest first. */
const summary = (list: ProbeSubtitleTrack[], indexes: number[]) => [...new Set(indexes.map(i => code(list[i])))].map(c => {
  const all = indexes.filter(i => code(list[i]) === c)
  const pictures = all.filter(i => isPicture(list[i])).length
  return { c, n: all.length, text: name(c), kinds: [all.length - pictures && `${all.length - pictures} text`, pictures && `${pictures} picture`].filter(Boolean).join(', ') }
}).sort((x, y) => y.n - x.n || x.text.localeCompare(y.text))

/** What the popup says before tracks are left out: what is lost, and what the new file does get. Null when all are kept. */
export function Removal({ list, keep, added, originalDeleted }: {
  list: ProbeSubtitleTrack[]; keep: number[]; added: Subtitle[]; originalDeleted: Gone
}) {
  const off = list.flatMap((_, i) => keep.includes(i) ? [] : [i])
  if (!off.length) return null
  const gets = [
    ...added.map(f => ({ key: `f${f.id}`, text: `${f.language ? name(code({ language: f.language } as ProbeSubtitleTrack)) : 'Unknown language'}, text`, from: f.origin && FROM[f.origin] ? `from ${FROM[f.origin]}` : 'from your file next to the movie' })),
    ...summary(list, keep).map(x => ({ key: x.c, text: `${x.text}, ${x.kinds}`, from: 'from the movie' }))]
  return <div className="space-y-3">
    <section><p className="flex items-center gap-2 font-medium text-warn"><TriangleAlert size={16} className="shrink-0" /> You lose {keep.length ? tracks(off.length) : list.length === 1 ? 'the only track in the movie' : `all ${list.length} tracks in the movie`}</p>
      <ul className="mt-1.5 max-h-56 overflow-auto rounded-lg border border-warn/40 bg-warn/5 px-3 py-2 grid gap-x-4 gap-y-0.5 sm:grid-cols-2">
        {summary(list, off).map(x => <li key={x.c}><span className="text-fg">{x.text}</span> · {x.kinds}</li>)}</ul></section>
    <section>{gets.length ? <><p className="flex items-center gap-2 font-medium text-good"><Check size={16} className="shrink-0" /> The new file gets</p>
      <ul className="mt-1.5 max-h-32 overflow-auto rounded-lg border border-good/40 bg-good/5 px-3 py-2 space-y-0.5">{gets.map(g => <li key={g.key}><span className="text-fg">{g.text}</span> · {g.from}</li>)}</ul></>
      : <p className="font-medium text-warn">The new file gets no subtitles at all.</p>}</section>
    {off.some(i => forced(list[i]) && keep.some(k => code(list[k]) === code(list[i]))) && <p className="text-warn">You keep a language but leave out one of its forced tracks. Those translate the scenes where people speak another language.</p>}
    <p className={originalDeleted ? 'text-warn' : ''}>{originalDeleted ? `The original is deleted ${WHEN[originalDeleted]}, so these tracks are gone for good.` : 'Your original keeps all its tracks.'}</p>
  </div>
}

/** Which of the existing subtitle tracks the converted files keep, for several videos at once. */
export default function SubtitleTracks({ mode, onMode, info, originalDeleted, titled = true }: {
  mode: TrackMode | ''; onMode: (m: TrackMode) => void; info: TrackInfo; originalDeleted: Gone; titled?: boolean
}) {
  const my = languageNames(info.languages)
  const removes = info.removed > 0 ? ` Removes ${tracks(info.removed)}.` : ''
  const modes: [TrackMode, string, string][] = [
    ['auto', `Only my languages, where a movie has more than ${info.limit} tracks`, `Keeps ${my} and forced tracks there. The other videos follow the setting of their library.`],
    ['languages', 'Keep my languages only (plus forced)', `Keeps ${my}.${info.nothing_mine ? ` ${info.nothing_mine === 1 ? 'A video' : 'Videos'} without any ${my} subtitles will keep all tracks.` : ''}`],
    ['keep', 'Keep all', 'New subtitles are added after them.'],
    ['text', 'Remove picture subtitles, keep text ones', 'Forced tracks stay. So does a picture subtitle when there is no other subtitle in its language.'],
  ]
  const most = info.most
  return <fieldset><legend className={titled ? 'font-medium mb-1' : 'sr-only'}>Which subtitle tracks to keep</legend>
    {most && (info.many > 0 || info.other > 0) && <p role="note" className="mb-2 rounded-lg border border-warn/40 bg-warn/10 px-3 py-2">
      <b className="font-medium">{mediaName(most)} has {most.tracks} subtitle {most.tracks === 1 ? 'track' : 'tracks'}{most.languages > 1 && ` in ${most.languages} languages`}.</b>{' '}
      {info.many > 1 && `${info.many} of these videos have more than ${info.limit}. `}
      {info.other > 0 ? `You can drop the ones you don't use.` : 'You can choose which ones to keep.'}</p>}
    {mode === '' && <p className="mb-1.5 text-xs text-muted">Each library follows its own setting, unless you choose here.</p>}
    <div className="grid gap-1.5">
      {modes.filter(([m]) => m !== 'auto' || info.auto > 0).map(([m, label, help]) =>
        <label key={m} className={`flex items-start gap-2.5 rounded-lg border p-2.5 cursor-pointer ${mode === m ? 'border-accent/60 bg-accent/5' : 'border-line hover:bg-panel2'}`}>
          <input type="radio" name="subtitle-tracks" className="mt-1" checked={mode === m} onChange={() => onMode(m)} />
          <span><span className="font-medium">{label}</span><span className="block text-xs text-muted">{help}{mode === m && removes}</span></span></label>)}
    </div>
    <p className="mt-1.5 text-xs text-muted">{originalDeleted ? `The original is deleted ${WHEN[originalDeleted]}, so removed tracks are gone for good.` : 'This is only about the new converted files. Your originals keep all their tracks.'}</p>
  </fieldset>
}

const Kind = ({ picture }: { picture: boolean }) => <span title={picture ? 'Images. Many Plex apps cannot show them without converting the whole movie.' : 'Works in nearly every Plex app.'}
  className={`inline-block w-14 shrink-0 rounded py-0.5 text-center text-xs ${picture ? 'bg-warn/15 text-warn' : 'bg-good/15 text-good'}`}>{picture ? 'Picture' : 'Text'}</span>

/** One list for one video: every subtitle it has, inside it or next to it. What is ticked goes into the new file. */
export function SubtitlePicker({ info, list, files, keep, onKeep, onEmbed, canAdd, originalDeleted, coming = false }: {
  info: TrackInfo; list: ProbeSubtitleTrack[]; files: Subtitle[]; keep: number[]; onKeep: (k: number[]) => void
  onEmbed: (files: Subtitle[], on: boolean) => void; canAdd: boolean; originalDeleted: Gone; coming?: boolean
}) {
  const [others, setOthers] = useState(false)
  const fileCode = (f: Subtitle) => code({ language: f.language } as ProbeSubtitleTrack)
  const mine = new Set([...info.languages.map(l => code({ language: l } as ProbeSubtitleTrack)), ...info.mine.filter(i => code(list[i]) === 'und').map(() => 'und')])
  const groups = [...new Set([...files.map(fileCode), ...list.map(code)])]
    .map(c => ({ c, name: name(c), files: files.filter(f => fileCode(f) === c), all: list.flatMap((t, i) => code(t) === c ? [i] : []) }))
    .sort((a, b) => a.name.localeCompare(b.name))
  const first = groups.filter(g => mine.has(g.c) || g.files.length > 0)
  const rest = groups.filter(g => !first.includes(g))
  const inside = (f: Subtitle) => canAdd && !!f.embed
  const count = (g: typeof groups[number]) => g.all.filter(i => keep.includes(i)).length + g.files.filter(inside).length
  const total = keep.length + files.filter(inside).length
  const set = (indexes: number[], on: boolean) => onKeep(on ? [...new Set([...keep, ...indexes])].sort((a, b) => a - b) : keep.filter(x => !indexes.includes(x)))
  const some = groups.filter(g => count(g) > 0)
  const otherTracks = rest.reduce((n, g) => n + g.all.length, 0)
  const row = 'flex items-center gap-2.5 px-3 py-2'
  const language = (g: typeof groups[number]) => <div key={g.c}>
    <p className="px-3 pt-2 text-xs font-medium text-muted">{g.name}</p>
    {g.files.map(f => <label key={`f${f.id}`} className={`${row} ${canAdd ? 'cursor-pointer hover:bg-panel2' : 'opacity-60'}`}>
      <input type="checkbox" disabled={!canAdd} checked={inside(f)} onChange={e => onEmbed([f], e.target.checked)} /><Kind picture={false} />
      <span className="min-w-0" title={f.path ?? undefined}>{[f.origin && FROM[f.origin] ? `From ${FROM[f.origin]}` : 'Your own file', f.forced && 'forced (only foreign-language parts)'].filter(Boolean).join(' · ')}
        {['synced', 'in_sync'].includes(f.status) && <span className="text-good"> · matches the speech</span>}<span className="text-muted"> · file next to the movie</span></span></label>)}
    {g.all.map((i, n) => <label key={i} className={`${row} cursor-pointer hover:bg-panel2`}>
      <input type="checkbox" checked={keep.includes(i)} onChange={e => set([i], e.target.checked)} /><Kind picture={isPicture(list[i])} />
      <span className="min-w-0 break-words">In the movie{g.all.length > 1 && `, ${n + 1} of ${g.all.length}`}<span className="text-muted">{[about(list[i]), list[i].title].filter(Boolean).map(x => ` · ${x}`)}</span></span></label>)}
  </div>
  return <fieldset><legend className="sr-only">Subtitles in the new file</legend>
    <div className="flex flex-wrap items-center gap-2 mb-2"><span className="flex-1 min-w-48 text-muted">Tick the ones you want in the new file.</span>
      <Button onClick={() => { onKeep(info.mine); onEmbed(files.filter(f => mine.has(fileCode(f))), true) }}>My languages</Button>
      <Button onClick={() => { onKeep(list.map((_, i) => i)); onEmbed(files, true) }}>All</Button>
      <Button onClick={() => { onKeep([]); onEmbed(files, false) }}>None</Button></div>
    <div className="rounded-lg border-2 border-line-strong divide-y-2 divide-line-strong">
      {first.map(language)}
      {rest.length > 0 && <div>
        <button type="button" aria-expanded={others} onClick={() => setOthers(o => !o)} className="flex w-full items-center gap-2 px-3 py-2.5 text-left hover:bg-panel2">
          <ChevronRight size={14} className={others ? 'rotate-90' : ''} /><span className="flex-1">{first.length ? 'Other languages' : 'Languages'}<span className="text-muted"> · {tracks(otherTracks)} in {rest.length} {rest.length === 1 ? 'language' : 'languages'}</span></span>
          <span className="text-xs text-muted">{rest.reduce((n, g) => n + count(g), 0) || 'none'} ticked</span></button>
        {others && <ul className="max-h-72 overflow-auto border-t border-line">{rest.map(g => <li key={g.c}><label className={`${row} cursor-pointer hover:bg-panel2`}>
          <input type="checkbox" checked={count(g) > 0} ref={el => { if (el) el.indeterminate = count(g) > 0 && count(g) < g.all.length }} onChange={() => set(g.all, count(g) < g.all.length)} />
          <span>{g.name}<span className="text-muted"> · {tracks(g.all.length)}, {g.all.every(i => isPicture(list[i])) ? 'picture' : g.all.some(i => isPicture(list[i])) ? 'text and picture' : 'text'}</span></span></label></li>)}</ul>}
      </div>}
    </div>
    {total ? <p className="mt-2"><b className="font-medium">The new file gets {total} {some.length === 1 ? `${some[0].name} ` : ''}{total === 1 ? 'subtitle' : 'subtitles'}</b>{some.length > 1 && `: ${and(some.map(g => `${count(g)} ${g.name}`))}`}.</p>
      : coming ? <p className="mt-2">Nothing is ticked yet. The subtitle being checked is added when it is ready.</p>
      : <p role="alert" className="mt-2 rounded-lg border border-warn/40 bg-warn/10 px-3 py-2 text-warn">Nothing is ticked, so the new file gets no subtitles.</p>}
    <p className="mt-1 text-xs text-muted">{originalDeleted ? `The original is deleted ${WHEN[originalDeleted]}, so tracks you leave out are gone for good.` : 'Your original keeps all its subtitles.'}
      {files.length > 0 && (canAdd ? ' A file next to the movie also stays there.' : ' This quality makes files that nothing can be added to, so the file only stays next to the movie.')}</p>
  </fieldset>
}
