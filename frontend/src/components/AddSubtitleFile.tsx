import { useEffect, useRef, useState } from 'react'
import { api, type MediaDetail, mediaName } from '../api'
import { Button, ErrorNote } from './ui'
import { useLanguages, useMyLanguages, usePoll } from './hooks'

const TYPES = '.srt,.ass,.ssa,.vtt'
const content = (file: File) => new Promise<string>((done, fail) => {
  const r = new FileReader()
  r.onload = () => done(String(r.result).split(',')[1] ?? '')
  r.onerror = () => fail(new Error('This file could not be read.'))
  r.readAsDataURL(file)
})

/** Adds a subtitle file the user already has. ``onAdded`` gets its id; its timing may still be being checked then. */
export default function AddSubtitleFile({ mediaId, converting = false, onAdded, onClose }: {
  mediaId: number; converting?: boolean; onAdded: (id: number) => void; onClose: () => void
}) {
  const ref = useRef<HTMLDialogElement>(null)
  const picker = useRef<HTMLInputElement>(null)
  const [file, setFile] = useState<File | null>(null)
  const [chosen, setLanguage] = useState<string | null>(null)
  const [forced, setForced] = useState(false)
  const [check, setCheck] = useState(true)
  const [embed, setEmbed] = useState(converting)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const { data: media } = usePoll(() => api.get<MediaDetail>(`/api/media/${mediaId}`), 0)
  const languages = useLanguages()
  const { data: settings } = useMyLanguages()
  const language = chosen ?? settings?.subtitle_languages[0] ?? 'eng'
  useEffect(() => { ref.current?.showModal() }, [])
  const add = async () => {
    if (!file) return
    if (file.size > 5 * 1024 * 1024) return setError('This file is too large for a text subtitle.')
    setBusy(true); setError(null)
    try {
      onAdded((await api.post<{ id: number }>(`/api/media/${mediaId}/subtitles/file`, { name: file.name, data: await content(file), language, forced, check, embed })).id)
    } catch (e) { setError((e as Error).message); setBusy(false) }
  }
  return <dialog ref={ref} aria-labelledby="add-file-title" onCancel={e => { e.preventDefault(); e.stopPropagation(); if (!busy) onClose() }}
    className="m-auto w-[min(34rem,calc(100vw-1.5rem))] rounded-xl border border-line bg-panel text-fg p-5 text-sm backdrop:bg-black/60">
    <h2 id="add-file-title" className="text-lg font-semibold">Add a subtitle file</h2>
    <p className="mt-1 text-muted break-words">{media ? mediaName(media) : ' '}</p>
    <div className="mt-4 space-y-4">
      <div className="flex flex-wrap items-center gap-3">
        <input ref={picker} type="file" accept={TYPES} className="hidden" aria-label="Subtitle file" onChange={e => { setFile(e.target.files?.[0] ?? null); setError(null) }} />
        <Button kind={file ? 'default' : 'primary'} disabled={busy} onClick={() => picker.current?.click()}>{file ? 'Choose another…' : 'Choose a file…'}</Button>
        <span className={`min-w-0 flex-1 break-words [overflow-wrap:anywhere] ${file ? '' : 'text-muted'}`}>{file?.name ?? 'Text subtitles: .srt, .ass, .ssa or .vtt'}</span></div>
      <label className="flex flex-col gap-1 w-fit"><span className="text-xs text-muted">Language of the subtitle</span>
        <select className="inp" value={language} disabled={busy} onChange={e => setLanguage(e.target.value)}>
          {languages?.map(l => <option key={l.code} value={l.code}>{l.name}</option>) ?? <option value={language}>…</option>}</select></label>
      <label className="flex items-start gap-2"><input type="checkbox" className="mt-1" checked={check} disabled={busy} onChange={e => setCheck(e.target.checked)} />
        <span>Check the timing against the speech<span className="block text-xs text-muted">{check ? 'Corrects it if it is off. Takes a few minutes, and a file that does not fit the movie is not added.' : 'The file is added at once, just as it is.'}</span></span></label>
      <label className="flex items-start gap-2"><input type="checkbox" className="mt-1" checked={embed} disabled={busy} onChange={e => setEmbed(e.target.checked)} />
        <span>Also add it as a track inside the movie<span className="block text-xs text-muted">{converting ? 'Needed if you want it in the new file.' : 'This happens the next time you convert the movie to MKV.'}</span></span></label>
      <label className="flex items-start gap-2"><input type="checkbox" className="mt-1" checked={forced} disabled={busy} onChange={e => setForced(e.target.checked)} />
        <span>It only translates the foreign-language parts (forced)</span></label>
      <p className="text-xs text-muted">A copy is saved next to the movie. Your own file stays where it is.</p>
      <ErrorNote error={error} />
    </div>
    <div className="mt-5 flex justify-end gap-2"><Button disabled={busy} onClick={onClose}>Cancel</Button>
      <Button kind={file ? 'primary' : 'default'} disabled={busy || !file} onClick={add}>{busy ? 'Adding…' : 'Add subtitle'}</Button></div>
  </dialog>
}
