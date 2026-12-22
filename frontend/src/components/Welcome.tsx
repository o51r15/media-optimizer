import { FolderPlus, X } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, type Library, type SystemStatus } from '../api'
import FolderPicker, { type Kind, type PickedFolder } from './FolderPicker'
import { LanguagePicker } from './MyLanguages'
import { Button } from './ui'
import { OPEN } from './setupEvent'

type Choice = { path: string; name: string; kind: Kind; error?: string }
const PROTECTION = [
  ['manual_approval', 'Ask me first', 'You look at each result and approve it. Nothing is replaced until then. Approving deletes the original, unless you choose to keep it in Settings. Best to start with.'],
  ['auto_recovery', 'Replace, but keep the original', 'The smaller file takes its place, and the original moves to a recovery folder. Space is freed when you empty that folder.'],
  ['separate_output', 'Keep both files', 'The new file is saved next to the original.'],
  ['auto_replace', 'Replace and delete the original', 'Saves space at once, but there is no way back. Each new file is checked first.'],
  ['dry_run', 'Only try it out', 'Converts to see how much would be saved. Your videos are never changed.'],
] as const

/** Opens by itself the first time, while there are no libraries. Cancelling is remembered. */
export default function Welcome() {
  const ref = useRef<HTMLDialogElement>(null)
  const go = useNavigate()
  const [step, setStep] = useState(1)
  const [list, setList] = useState<Choice[]>([])
  const [found, setFound] = useState<PickedFolder[]>([])
  const [browse, setBrowse] = useState(false)
  const [mode, setMode] = useState('manual_approval')
  const [languages, setLanguages] = useState(['eng'])
  const [gpus, setGpus] = useState(false)
  const [test, setTest] = useState(true)
  const [testing, setTesting] = useState(false)
  const [busy, setBusy] = useState(false)
  const [added, setAdded] = useState(0)

  const show = async () => {
    if (ref.current?.open) return
    setStep(1); setList([]); setAdded(0); setMode('manual_approval'); setBrowse(false)
    ref.current?.showModal()
    api.get<{ subtitle_languages: string[] }>('/api/settings').then(s => setLanguages(s.subtitle_languages)).catch(() => {})
    api.get<SystemStatus>('/api/system/status').then(s => setGpus(!!s.engines.handbrake.path && !!s.engines.ffmpeg.path && !s.hw_tested_version)).catch(() => {})
    api.post<PickedFolder[]>('/api/folders/suggestions').then(f => { setFound(f); if (!f.length) setBrowse(true) }).catch(() => setBrowse(true))
  }
  useEffect(() => {
    Promise.all([api.get<{ welcome_done?: boolean }>('/api/settings'), api.get<Library[]>('/api/libraries')])
      .then(([s, libs]) => { if (!s.welcome_done && !libs.length) show() }).catch(() => {})
    window.addEventListener(OPEN, show)
    return () => window.removeEventListener(OPEN, show)
  }, [])  // eslint-disable-line react-hooks/exhaustive-deps

  const close = () => { ref.current?.close(); api.put('/api/settings/welcome_done', { value: true }).catch(() => {}) }
  const add = (folders: PickedFolder[]) => setList(l => [...l, ...folders.filter(f => !l.some(x => x.path.toLowerCase() === f.path.toLowerCase()))
    .map(f => ({ path: f.path, name: f.name, kind: f.kind ?? 'movies' as Kind }))])
  const change = (path: string, v: Partial<Choice>) => setList(l => l.map(x => x.path === path ? { ...x, ...v } : x))
  const finish = async () => {
    setBusy(true)
    const failed: Choice[] = []
    await api.put('/api/settings/subtitle_languages', { value: languages }).catch(() => {})  // before the libraries, which start with it
    for (const c of list) {
      try {
        const lib = await api.post<Library>('/api/libraries', { name: c.name, kind: c.kind, root_path: c.path, protection_mode: mode })
        await api.post(`/api/libraries/${lib.id}/scan`)
        setAdded(n => n + 1)
      } catch (e) { failed.push({ ...c, error: String((e as Error).message) }) }
    }
    setBusy(false)
    setList(failed)
    if (failed.length) { setStep(1); return }
    done()
  }
  const done = () => {
    if (gpus && test) { setTesting(true); api.post('/api/system/hardware-test').catch(() => {}).finally(() => setTesting(false)) }
    close()
    go('/batch')
  }
  const rest = found.filter(f => !list.some(x => x.path === f.path))

  return (<>
    {testing && <div role="status" className="fixed bottom-4 right-4 max-md:bottom-20 max-md:left-4 z-20 max-w-sm rounded-lg border border-line bg-panel px-4 py-3 text-sm shadow-lg">
      Testing your GPU and CPU encoders, about a minute. Wait for this before you start converting, or the slower encoder may be used.</div>}
    <dialog ref={ref} aria-labelledby="setup-title" onCancel={e => { e.preventDefault(); if (!busy) close() }}
      className="m-auto w-[min(42rem,calc(100vw-1.5rem))] max-h-[calc(100dvh-1.5rem)] overflow-hidden rounded-xl border border-line bg-panel text-fg p-0 backdrop:bg-black/60">
      <div className="flex flex-col max-h-[calc(100dvh-1.75rem)]">
        <header className="px-5 pt-5 pb-3">
          <p className="text-xs text-muted">Step {step} of 2</p>
          <h2 id="setup-title" className="text-lg font-semibold">{step === 1 ? 'Where are your movies and shows?' : 'What should happen to your originals?'}</h2>
          <p className="mt-1 text-sm text-muted">{step === 1 ? 'Media Optimizer makes videos smaller to free up space. Point it at your folders and it looks through them. Nothing is converted until you say so.'
            : 'You can change this later for each library.'}</p>
        </header>
        <div className="flex-1 overflow-auto px-5 pb-4 text-sm space-y-3">
          {step === 1 ? <>
            {!!list.length && <ul className="space-y-2" aria-label="Chosen folders">{list.map(c => <li key={c.path} className={`rounded-lg border p-2.5 ${c.error ? 'border-bad/50' : 'border-accent/50 bg-accent/5'}`}>
              <div className="flex items-center gap-2">
                <div className="flex-1 min-w-0"><div className="font-medium truncate">{c.name}</div><div className="text-xs text-muted truncate" title={c.path}>{c.path}</div></div>
                <select className="inp" aria-label={`What is in ${c.name}`} value={c.kind} onChange={e => change(c.path, { kind: e.target.value as Kind })}>
                  <option value="movies">Movies</option><option value="tv">TV shows</option><option value="other">Other videos</option></select>
                <Button title={`Remove ${c.name} from this list`} onClick={() => setList(l => l.filter(x => x !== c))}><X size={14} /></Button>
              </div>
              {c.error && <p className="mt-1.5 text-xs text-bad [overflow-wrap:anywhere]" role="alert">{c.error}</p>}
            </li>)}</ul>}
            {!!rest.length && <div><p className="text-xs text-muted mb-1.5">Found on this computer</p><div className="flex flex-wrap gap-2">
              {rest.map(f => <button key={f.path} type="button" onClick={() => add([f])} title={`Add ${f.path}`} className="inline-flex items-center gap-2 px-3 h-9 rounded-md border border-line hover:bg-panel2 max-w-full">
                <FolderPlus size={14} className="text-accent shrink-0" /><span className="truncate">{f.path}</span></button>)}</div></div>}
            {browse ? <FolderPicker onPick={add} picked={list.map(x => x.path)} />
              : <Button onClick={() => setBrowse(true)}><FolderPlus size={14} /> Choose another folder…</Button>}
          </> : <>
            <fieldset className="space-y-1"><legend className="sr-only">What happens to originals</legend>
              {PROTECTION.map(([key, label, hint]) => <label key={key} className={`flex items-start gap-3 rounded-lg border p-2.5 cursor-pointer ${mode === key ? 'border-accent/60 bg-accent/5' : 'border-transparent hover:bg-panel2'}`}>
                <input type="radio" name="mode" className="mt-1" checked={mode === key} onChange={() => setMode(key)} />
                <span><span className="font-medium">{label}</span><span className="block text-xs text-muted">{hint}</span></span></label>)}</fieldset>
            <div className="border-t border-line pt-3 px-2.5"><p className="font-medium">Which languages do you want subtitles in?</p>
              <p className="mb-2 text-xs text-muted">Movies can come with dozens of subtitle tracks. The app checks only these, and suggests leaving out the rest.</p>
              <LanguagePicker value={languages} onChange={setLanguages} /></div>
            {gpus && <label className="flex items-start gap-3 border-t border-line pt-3 px-2.5"><input type="checkbox" className="mt-1" checked={test} onChange={e => setTest(e.target.checked)} />
              <span><span className="font-medium">Test my GPU &amp; CPU encoders now</span><span className="block text-xs text-muted">Checks your graphics card and processor encoders (plus 4K split-frame and CUDA verification) using made-up clips. Takes about a minute.</span></span></label>}
          </>}
        </div>
        <footer className="flex items-center gap-2 px-5 py-3 border-t border-line">
          <Button disabled={busy} onClick={close}>Cancel</Button>
          <span className="flex-1 text-xs text-muted text-right max-sm:hidden">{step === 1 && !list.length && !added ? 'Choose at least one folder' : ''}</span>
          {step === 2 && <Button disabled={busy} onClick={() => setStep(1)}>Back</Button>}
          {step === 1 && added && !list.length ? <Button kind="primary" onClick={done}>Finish</Button>
            : step === 1 ? <Button kind="primary" disabled={!list.length} onClick={() => setStep(2)}>Next</Button>
            : <Button kind="primary" disabled={busy || !list.length} onClick={finish}>{busy ? 'Starting…' : 'Start scanning'}</Button>}
        </footer>
      </div>
    </dialog>
  </>)
}
