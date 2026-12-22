import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, type MediaDetail, mediaName, type Subtitle, type SubtitleSource } from '../api'
import { SubtitleCredit } from './SubtitleSources'
import AddSubtitleFile from './AddSubtitleFile'
import AddedSubtitle from './AddedSubtitle'
import SubtitleProgress from './SubtitleProgress'
import { Button, ErrorNote } from './ui'
import { useMyLanguages, usePoll } from './hooks'
import { WORKING } from './progressText'

type Found = {
  number: number; source: string; source_name: string; release: string; exact: boolean; downloads: number; rating: number
  hearing_impaired: boolean; forced: boolean; matches: boolean; language: string | null; other_language: string | null
}
type Answer = { candidates: Found[]; problems: { source: string; message: string }[] }

const LANGUAGE = 'find-subtitles-language'
const remembered = () => { try { return localStorage.getItem(LANGUAGE) } catch { return null } }

/** Looks for a text subtitle online, and saves the one that matches the speech next to the video. */
export default function FindSubtitles({ mediaId, converting = false, onClose }: { mediaId: number; converting?: boolean; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null)
  const [chosen, setLanguage] = useState(remembered)
  const [source, setSource] = useState<string | null>(null)
  const [answer, setAnswer] = useState<Answer | null>(null)
  const [pick, setPick] = useState<number | null>(null)
  const [embed, setEmbed] = useState(converting)
  const [busy, setBusy] = useState(false)
  const [adding, setAdding] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [job, setJob] = useState<number | null>(null)
  const { data: media } = usePoll(() => api.get<MediaDetail>(`/api/media/${mediaId}`), 0)
  const { data: languages } = usePoll(() => api.get<{ code: string; name: string }[]>('/api/subtitle-languages'), 0)
  const { data: settings } = useMyLanguages()
  const language = chosen ?? settings?.subtitle_languages[0] ?? 'eng'
  const { data: sources } = usePoll(() => api.get<SubtitleSource[]>('/api/subtitle-sources'), 0)
  const { data: subs } = usePoll(async () => job ? api.get<Subtitle[]>(`/api/media/${mediaId}/subtitles`) : [], 1500, [job])
  useEffect(() => { ref.current?.showModal() }, [])

  const usable = sources?.filter(s => s.enabled && s.ready) ?? []
  const from = source ?? (usable.some(s => s.id === 'plex') ? 'plex' : '')  // Plex needs no extra account
  const result = subs?.find(s => s.id === job)
  const working = !!job && (!result || WORKING.includes(result.status))
  const forget = () => { setAnswer(null); setPick(null); setJob(null); setError(null) }

  const run = async (what: () => Promise<void>) => {
    setBusy(true); setError(null)
    try { await what() } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  const search = () => run(async () => {
    forget()
    setAnswer(await api.post<Answer>(`/api/media/${mediaId}/subtitles/search`, { language, source: from || undefined }))
  })
  const add = (number: number | null) => run(async () => {
    setJob((await api.post<{ id: number }>(`/api/media/${mediaId}/subtitles/add`, { language, number, embed })).id)
  })

  return (
    <dialog ref={ref} aria-labelledby="find-subs-title" onCancel={e => { e.preventDefault(); e.stopPropagation(); onClose() }}
      className="m-auto w-[min(46rem,calc(100vw-1.5rem))] max-h-[calc(100dvh-1.5rem)] overflow-hidden rounded-xl border border-line bg-panel text-fg p-0 backdrop:bg-black/60">
      <div className="flex flex-col max-h-[calc(100dvh-1.75rem)]">
        <header className="px-5 pt-5 pb-3">
          <h2 id="find-subs-title" className="text-lg font-semibold">Find subtitles</h2>
          <p className="mt-1 text-sm text-muted break-words">{media ? mediaName(media) : ' '}</p>
        </header>
        <div className="flex-1 overflow-auto px-5 pb-4 text-sm space-y-4">
          <p className="text-muted">Finds text subtitles, checks them against the speech, and saves the one that fits next to the video. Plex then lists it under its language. Your video and the subtitles in it are not changed.</p>
          <div className="flex flex-wrap items-end gap-3">
            <label className="flex flex-col gap-1"><span className="text-xs text-muted">Language</span>
              <select className="inp" value={language} disabled={busy || working} onChange={e => { setLanguage(e.target.value); forget(); try { localStorage.setItem(LANGUAGE, e.target.value) } catch { /* only a convenience */ } }}>
                {languages?.map(l => <option key={l.code} value={l.code}>{l.name}</option>) ?? <option value={language}>…</option>}</select></label>
            <label className="flex flex-col gap-1"><span className="text-xs text-muted">Where to look</span>
              <select className="inp" value={from} disabled={busy || working} onChange={e => { setSource(e.target.value); forget() }}>
                <option value="">All sources</option>
                {usable.map(s => <option key={s.id} value={s.id}>{s.name}{s.id === 'plex' ? ' (experimental)' : ''}</option>)}</select></label>
            <Button kind={answer ? 'default' : 'primary'} disabled={busy || working || !usable.length} onClick={search}>{busy && !answer ? 'Searching…' : 'Search'}</Button>
          </div>
          {sources && <p className="text-xs text-muted">{usable.length ? 'Nothing suitable? Try another source. ' : 'No source is ready yet. '}
            Some sites need a free account or key. <Link to="/settings#subtitle-sources" className="text-accent underline">Set up sources in Settings</Link></p>}
          {!job && <p className="flex flex-wrap items-center gap-2"><Button disabled={busy} onClick={() => setAdding(true)}>Add a subtitle file…</Button><span className="text-xs text-muted">If you already have one.</span></p>}
          {from === 'plex' && <p className="text-xs text-muted">Plex is experimental here. The app briefly adds the subtitle in Plex to get the file, then takes it out again and puts your subtitle choice back. You are told if that does not work.</p>}
          <ErrorNote error={error} />

          {answer && !job && <div className="space-y-3" role="status">
            {answer.problems.map(p => <p key={p.source} className="text-warn">{p.source}: {p.message}.</p>)}
            {!answer.candidates.length ? <p>No text subtitles were found{answer.problems.length ? '' : ' for this video in this language'}.</p> : <>
              <fieldset><legend className="font-medium mb-1">{answer.candidates.length} found, best match first</legend>
                <p className="text-xs text-muted mb-2">Sorted by how well the name fits your file, then by score or downloads.</p>
                <div className="max-h-72 overflow-auto rounded-lg border border-line divide-y divide-line">
                  {answer.candidates.map(c => <label key={c.number} className={`flex items-start gap-2.5 px-3 py-2 cursor-pointer ${pick === c.number ? 'bg-accent/10' : 'hover:bg-panel2'}`}>
                    <input type="radio" name="subtitle" className="mt-1" checked={pick === c.number} onChange={() => setPick(c.number)} />
                    <span className="min-w-0"><span className="block break-words [overflow-wrap:anywhere]">{c.release || 'No release name'}{c.matches && <span className="ml-2 inline-block rounded bg-good/15 px-2 py-0.5 text-xs text-good whitespace-nowrap">Matches your file</span>}</span>
                      <span className="block text-xs text-muted">{[c.source_name, c.language, c.exact && 'made for this exact file', c.downloads > 0 && (c.source === 'plex' ? `score ${c.downloads}` : `${c.downloads.toLocaleString()} downloads`), c.rating > 0 && `rated ${c.rating} of 10`,
                        c.hearing_impaired && 'with sound descriptions (SDH)', c.forced && 'forced: only foreign-language scenes'].filter(Boolean).join(' · ')}{c.other_language && <span className="text-warn"> · name of a {c.other_language} release</span>}</span></span></label>)}
                </div></fieldset>
              <label className="flex items-start gap-2"><input type="checkbox" className="mt-1" checked={embed} onChange={e => setEmbed(e.target.checked)} />
                <span>Also add it as a track inside the movie<span className="block text-xs text-muted">{converting ? 'Needed if you want it in the new file.' : 'This happens the next time you convert the movie to MKV.'} It is never switched on by default.</span></span></label>
              <p className="text-xs text-muted">If the one you pick does not match the speech, the next best ones are tried.</p>
            </>}
          </div>}

          {job && !working && result?.status === 'synced' ? <AddedSubtitle s={result} language={languages?.find(l => l.code === result.language)?.name ?? language} />
          : working ? <SubtitleProgress s={result}>{converting ? 'You can close this window. The Convert window shows how far it is.' : 'You can close this window; the result is also on the Subtitles page, under Done.'}</SubtitleProgress>
          : job && <div role="status" className="rounded-lg border border-warn/40 bg-warn/10 p-3"><p className="break-words [overflow-wrap:anywhere]">{result?.message}</p></div>}
          <p className="text-xs text-muted"><SubtitleCredit /></p>
        </div>
        <footer className="flex flex-wrap items-center justify-between gap-2 px-5 py-3 border-t border-line">
          <Button onClick={onClose}>Close</Button>
          {!!answer?.candidates.length && (job && !working
            ? <Button onClick={() => setJob(null)}>Back to the list</Button>
            : !job && <div className="flex gap-2">
              <Button kind={pick === null ? 'primary' : 'default'} disabled={busy || !answer.candidates.some(c => !c.forced)} title="Tries them from the top until one matches the speech" onClick={() => add(null)}>Auto: try the best few</Button>
              <Button kind={pick === null ? 'default' : 'primary'} disabled={busy || pick === null} onClick={() => add(pick)}>Add the one I picked</Button></div>)}
        </footer>
      </div>
      {adding && <AddSubtitleFile mediaId={mediaId} converting={converting} onAdded={id => { setAdding(false); forget(); setJob(id) }} onClose={() => setAdding(false)} />}
    </dialog>
  )
}
