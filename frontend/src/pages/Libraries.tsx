import { ArrowUp, FolderPlus, Pause, Pencil, Play, RefreshCw, Trash2, X } from 'lucide-react'
import { type FormEvent, useEffect, useRef, useState } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { api, bytes, type Library, type Profile, type SystemStatus } from '../api'
import ConfirmDialog from '../components/ConfirmDialog'
import FolderPicker from '../components/FolderPicker'
import { Bar, Button, Card, Empty, ErrorNote, Page } from '../components/ui'
import { usePoll } from '../components/hooks'

type Scan = { library_id: number; running: boolean; paused: boolean; found: number; probed: number; cached: number; errors: number; current: string | null }

const MODES: Record<string, string> = {
  dry_run: 'Dry run (never modify media)',
  manual_approval: 'Manual approval (default)',
  auto_recovery: 'Automatic, keep original in recovery folder',
  auto_replace: 'Replace and delete the original',
  separate_output: 'Separate output (keep both)',
}

const HARDWARE_MODES: Record<string, string> = {
  auto: 'Automatic (graphics card if verified)',
  gpu: 'Graphics card',
  cpu: 'Processor',
}

const SYNC_LABEL = 'Add synced subtitle tracks during conversion'
const WATCH_LABEL = 'Watch this folder for new files'
const AUTO_LABEL = 'Optimize new media automatically'
const DOWNLOAD_LABEL = 'Download missing subtitles from the sites set up in Settings'

function EditLibraryDialog({
  lib,
  profiles,
  onSave,
  onClose,
}: {
  lib: Library
  profiles: Profile[]
  onSave: (patch: Record<string, unknown>) => Promise<void>
  onClose: () => void
}) {
  const ref = useRef<HTMLDialogElement>(null)
  const [name, setName] = useState(lib.name)
  const [profile, setProfile] = useState(lib.profile)
  const [protectionMode, setProtectionMode] = useState(lib.protection_mode)
  const [hardware, setHardware] = useState(lib.hardware || 'auto')
  // Rounded for display, so it is only saved when it was changed.
  const [minSizeStart] = useState(() => String(Number((lib.min_size_bytes / 2 ** 30).toFixed(2))))
  const [minSizeGb, setMinSizeGb] = useState(minSizeStart)
  const [tempPath, setTempPath] = useState(lib.temp_path ?? '')
  const [recoveryPath, setRecoveryPath] = useState(lib.recovery_path ?? '')
  const [subtitleTracks, setSubtitleTracks] = useState(lib.subtitle_tracks)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)

  useEffect(() => {
    const el = ref.current
    if (el && !el.open) el.showModal()
  }, [])

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    setBusy(true)
    setErr(null)
    try {
      await onSave({
        name: name.trim(),
        profile,
        protection_mode: protectionMode,
        hardware,
        subtitle_tracks: subtitleTracks,
        ...(minSizeGb !== minSizeStart && { min_size_bytes: Math.max(0, Math.round(Number(minSizeGb || 0) * 2 ** 30)) }),
        temp_path: tempPath.trim(),
        recovery_path: recoveryPath.trim(),
      })
      onClose()
    } catch (x) {
      setErr(String((x as Error).message))
      setBusy(false)
    }
  }

  return (
    <dialog
      ref={ref}
      aria-labelledby="edit-lib-title"
      onCancel={e => { e.preventDefault(); if (!busy) onClose() }}
      className="m-auto w-[min(38rem,calc(100vw-1.5rem))] max-h-[calc(100dvh-1.5rem)] overflow-hidden rounded-xl border border-line bg-panel text-fg p-0 backdrop:bg-black/60"
    >
      <form onSubmit={submit} className="flex flex-col max-h-[calc(100dvh-1.75rem)]">
        <header className="px-5 pt-5 pb-3 border-b border-line">
          <h2 id="edit-lib-title" className="text-lg font-semibold">Edit library</h2>
          <p className="text-xs text-muted truncate mt-0.5">{lib.root_path}</p>
        </header>
        <div className="flex-1 overflow-auto p-5 grid grid-cols-1 md:grid-cols-2 gap-3 text-sm">
          {err && <div className="md:col-span-2"><ErrorNote error={err} /></div>}
          <Field label="Name"><input required className="inp" value={name} onChange={e => setName(e.target.value)} /></Field>
          <Field label="Profile">
            <select className="inp" value={profile} onChange={e => setProfile(e.target.value)}>
              {profiles.map(p => <option key={p.key} value={p.key}>{p.name}</option>)}
            </select>
          </Field>
          <Field label="Original file protection">
            <select className="inp" value={protectionMode} onChange={e => setProtectionMode(e.target.value)}>
              {Object.entries(MODES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
            {protectionMode === 'auto_replace' && <span role="alert" className="text-xs text-bad">Originals are deleted after each conversion, without asking you. There is no way back.</span>}
          </Field>
          <Field label="Hardware">
            <select className="inp" value={hardware} onChange={e => setHardware(e.target.value)}>
              {Object.entries(HARDWARE_MODES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
          </Field>
          <Field label="Minimum file size (GB)">
            <input type="number" min="0" step="any" className="inp" value={minSizeGb} onChange={e => setMinSizeGb(e.target.value)} />
          </Field>
          <Field label="Subtitle tracks in converted files" wide>
            <select className="inp" value={subtitleTracks} onChange={e => setSubtitleTracks(e.target.value as Library['subtitle_tracks'])}>
              <option value="keep">Keep all existing tracks</option>
              <option value="languages">Keep my languages only (plus forced)</option>
              <option value="text">Remove picture subtitles, keep text ones</option>
            </select>
            <span className="text-xs text-muted">Forced tracks always stay. Your languages are set in Settings; a file with nothing in them keeps all its tracks. You can choose differently for each conversion.</span>
          </Field>
          <Field label="Temporary conversion folder (optional)" wide>
            <input className="inp" value={tempPath} onChange={e => setTempPath(e.target.value)} placeholder="Leave blank to use default work folder" />
          </Field>
          <Field label="Recovery folder for originals (optional)" wide>
            <input className="inp" value={recoveryPath} onChange={e => setRecoveryPath(e.target.value)} placeholder="Leave blank to use .mediaopt-recovery inside library" />
          </Field>
        </div>
        <footer className="flex items-center justify-end gap-2 px-5 py-3 border-t border-line">
          <Button disabled={busy} onClick={onClose}>Cancel</Button>
          <Button type="submit" kind="primary" disabled={busy}>{busy ? 'Saving…' : 'Save changes'}</Button>
        </footer>
      </form>
    </dialog>
  )
}

export default function Libraries() {
  const { data: libs, error, refresh } = usePoll(() => api.get<Library[]>('/api/libraries'), 5000)
  const { data: scans } = usePoll(() => api.get<Scan[]>('/api/scans'), 1500)
  const { data: profiles } = usePoll(() => api.get<Profile[]>('/api/profiles'), 0)
  const { data: languages } = usePoll(() => api.get<{ code: string; name: string }[]>('/api/subtitle-languages'), 0)
  const langName = (c: string) => languages?.find(x => x.code === c)?.name ?? c
  const { data: sys } = usePoll(() => api.get<SystemStatus>('/api/system/status'), 0)
  const [err, setErr] = useState<string | null>(null)
  const [adding, setAdding] = useState(false)
  // Only after "Add TV shows": an arrow at the button, until it is pressed. Forgotten in the history, so it does not come back.
  const location = useLocation(), go = useNavigate()
  const [tv, setTv] = useState(location.state?.add === 'tv')
  const [arrow, setArrow] = useState(tv)
  useEffect(() => { if (location.state) go('.', { replace: true, state: null }) }, [location.state, go])
  const [editing, setEditing] = useState<Library | null>(null)
  const [deleting, setDeleting] = useState<Library | null>(null)
  const [root, setRoot] = useState('')
  const [browse, setBrowse] = useState(false)

  const act = (p: Promise<unknown>) => p.then(() => { setErr(null); refresh() }).catch(e => setErr(String(e.message)))
  const submit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault()
    const f = new FormData(e.currentTarget)
    const body = Object.fromEntries([...f.entries()].filter(([, v]) => v !== ''))
    act(api.post('/api/libraries', {
      ...body,
      min_size_bytes: Math.round(Number(body.min_size_gb ?? 0) * 2 ** 30),
      min_size_gb: undefined,
      watch: f.has('watch'),
      auto_optimize: f.has('auto_optimize'),
      add_synced_subtitles: f.has('add_synced_subtitles'),
      download_subtitles: f.has('download_subtitles'),
    }).then(() => { setAdding(false); setTv(false); setRoot('') }))
  }

  return (
    <Page title="Libraries" actions={<span className="relative">
      <Button kind="primary" onClick={() => { if (adding) setTv(false); setArrow(false); setAdding(!adding) }}><FolderPlus size={14} /> Add library</Button>
      {arrow && <span role="status" className="nudge pointer-events-none absolute right-0 top-full z-20 mt-2 flex flex-col items-end text-accent">
        <ArrowUp size={28} strokeWidth={2.5} className="mr-10" aria-hidden />
        <span className="mt-1 whitespace-nowrap rounded-lg border border-accent bg-panel px-3 py-1.5 text-sm font-medium shadow-lg">Click here to add your TV shows</span></span>}</span>}>
      <ErrorNote error={error ?? err} />
      {adding && (
        <Card title="New library" className="mb-4">
          <form onSubmit={submit} className="grid grid-cols-1 md:grid-cols-2 gap-3 text-sm">
            <Field label="Name"><input name="name" required className="inp" placeholder={tv ? 'TV Shows' : 'Movies'} defaultValue={tv ? 'TV Shows' : ''} /></Field>
            <Field label="Type"><select name="kind" className="inp" defaultValue={tv ? 'tv' : 'movies'}><option value="movies">Movies</option><option value="tv">TV</option><option value="other">Other</option></select></Field>
            <Field label="Media folder (local path or UNC share, e.g. \\NAS\Movies)" wide><span className="flex gap-2"><input name="root_path" required className="inp flex-1 min-w-0" placeholder={tv ? 'H:\\Shows' : 'H:\\Movies'} value={root} onChange={e => setRoot(e.target.value)} />
              <Button onClick={() => setBrowse(!browse)}>Browse…</Button></span></Field>
            {sys?.service && <p className="md:col-span-2 text-xs text-muted -mt-1">The app runs as a Windows service, which cannot see mapped drives such as M:. For a folder on another computer, enter its network path, such as \\Server\Share\Movies. The service's account must be allowed to open it.</p>}
            {browse && <div className="md:col-span-2 text-sm"><FolderPicker single verb="Use" onPick={f => { setRoot(f[0].path); setBrowse(false) }} /></div>}
            <Field label="Temporary conversion folder (fast local disk; optional)"><input name="temp_path" className="inp" /></Field>
            <Field label="Recovery folder for originals (optional)"><input name="recovery_path" className="inp" /></Field>
            <Field label="Profile"><select name="profile" defaultValue="balanced" className="inp">{profiles?.map(p => <option key={p.key} value={p.key}>{p.name}</option>)}</select></Field>
            <Field label="Original file protection"><select name="protection_mode" defaultValue="manual_approval" className="inp">
              {Object.entries(MODES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></Field>
            <Field label="Minimum file size (GB)"><input name="min_size_gb" type="number" step="0.1" defaultValue="0" className="inp" /></Field>
            <label className="md:col-span-2 flex items-center gap-2"><input name="watch" type="checkbox" /> {WATCH_LABEL}</label>
            <label className="md:col-span-2 flex items-center gap-2"><input name="auto_optimize" type="checkbox" /> {AUTO_LABEL}</label>
            <label className="md:col-span-2 flex items-center gap-2"><input name="add_synced_subtitles" type="checkbox" defaultChecked /> {SYNC_LABEL}</label>
            <label className="md:col-span-2 flex items-center gap-2"><input name="download_subtitles" type="checkbox" /> {DOWNLOAD_LABEL}</label>
            <div className="md:col-span-2 flex gap-2"><Button type="submit" kind="primary">Save</Button><Button onClick={() => { setAdding(false); setTv(false) }}>Cancel</Button></div>
          </form>
        </Card>)}
      {!libs?.length ? <Empty>No libraries yet. The app only opens videos in folders you add here.</Empty> :
        <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
          {libs.map(l => {
            const s = scans?.find(x => x.library_id === l.id && x.running)
            return (
              <Card key={l.id}>
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0">
                    <div className="font-semibold">{l.name} <span className="text-xs text-muted uppercase ml-1">{l.kind}</span></div>
                    <div className="text-xs text-muted truncate" title={l.root_path}>{l.root_path}</div>
                  </div>
                  <div className="flex gap-1.5 shrink-0">
                    {s ? <>
                      <Button onClick={() => act(api.post(`/api/libraries/${l.id}/scan/pause?paused=${!s.paused}`))}>{s.paused ? <Play size={14} /> : <Pause size={14} />}</Button>
                      <Button onClick={() => act(api.post(`/api/libraries/${l.id}/scan/cancel`))}>Stop</Button></>
                      : <Button onClick={() => act(api.post(`/api/libraries/${l.id}/scan`))}><RefreshCw size={14} /> Scan</Button>}
                    <Button title={`Edit settings for ${l.name}`} onClick={() => setEditing(l)}>
                      <Pencil size={14} /> Edit
                    </Button>
                    <Button kind="danger" title="Remove from app (files are not deleted)" aria-label={`Remove ${l.name}`} onClick={() => setDeleting(l)}>
                      <Trash2 size={14} />
                    </Button>
                  </div>
                </div>
                {!l.reachable && <div className="mt-2 text-xs text-bad">Folder not reachable by the service account.</div>}
                {s && <div className="mt-2 text-xs text-muted">Scanning… {s.found} found, {s.probed} analysed, {s.cached} unchanged{s.errors ? `, ${s.errors} errors` : ''}
                  <div className="truncate">{s.current}</div></div>}
                <div className="grid grid-cols-3 gap-3 mt-3 text-sm">
                  <div><div className="text-xs text-muted">Files</div>{l.stats.files}</div>
                  <div><div className="text-xs text-muted">Size</div>{bytes(l.stats.bytes)}</div>
                  <div><div className="text-xs text-muted">Est. recoverable</div><span className="text-good">{bytes(l.stats.estimated_recoverable_bytes)}</span></div>
                </div>
                {l.disk && <div className="mt-3"><div className="flex justify-between text-xs text-muted mb-1"><span>Disk</span><span>{bytes(l.disk.free)} free of {bytes(l.disk.total)}</span></div>
                  <Bar value={l.disk.used} max={l.disk.total} tone={l.disk.free / l.disk.total < 0.15 ? 'warn' : 'accent'} /></div>}
                <div className="mt-3 pt-3 border-t border-line grid grid-cols-1 sm:grid-cols-2 gap-x-4 gap-y-2 text-xs">
                  <label className="flex items-center gap-2 text-muted">
                    <span>Profile</span>
                    <select aria-label={`Profile for ${l.name}`} className="inp flex-1 min-w-0 text-fg" value={l.profile}
                      onChange={e => act(api.patch(`/api/libraries/${l.id}`, { profile: e.target.value }))}>
                      {profiles?.map(p => <option key={p.key} value={p.key}>{p.name}</option>)}
                    </select>
                  </label>
                  <div className="flex items-center text-muted truncate" title={MODES[l.protection_mode]}>
                    Protection: <span className="text-fg ml-1 truncate">{MODES[l.protection_mode]}</span>
                  </div>
                  <div className="text-muted">Hardware: <span className="text-fg">{HARDWARE_MODES[l.hardware] ?? l.hardware}</span></div>
                  {l.min_size_bytes > 0 && <div className="text-muted">Minimum size <span className="text-fg">{bytes(l.min_size_bytes)}</span></div>}
                </div>
                <label className="mt-3 flex items-center gap-2 text-xs"><input type="checkbox" checked={!!l.watch}
                  onChange={e => act(api.patch(`/api/libraries/${l.id}`, { watch: e.target.checked }))} /> {WATCH_LABEL}</label>
                <label className="mt-1.5 flex items-center gap-2 text-xs"><input type="checkbox" checked={!!l.auto_optimize}
                  onChange={e => act(api.patch(`/api/libraries/${l.id}`, { auto_optimize: e.target.checked }))} /> {AUTO_LABEL}</label>
                {!!(l.watch || l.auto_optimize) && <label className="mt-1.5 ml-5 flex flex-wrap items-center gap-2 text-xs text-muted">New files must be unchanged for
                  <select className="inp" value={l.settle_seconds} onChange={e => act(api.patch(`/api/libraries/${l.id}`, { settle_seconds: Number(e.target.value) }))}>
                    {[...new Set([60, 120, 300, 600, 1800, l.settle_seconds])].sort((a, b) => a - b).map(sec =>
                      <option key={sec} value={sec}>{sec % 60 ? `${sec} seconds` : sec === 60 ? '1 minute' : `${sec / 60} minutes`}</option>)}</select></label>}
                <label className="mt-1.5 flex items-center gap-2 text-xs"><input type="checkbox" checked={!!l.add_synced_subtitles}
                  onChange={e => act(api.patch(`/api/libraries/${l.id}`, { add_synced_subtitles: e.target.checked }))} /> {SYNC_LABEL}</label>
                <label className="mt-1.5 flex items-center gap-2 text-xs"><input type="checkbox" checked={!!l.download_subtitles}
                  onChange={e => act(api.patch(`/api/libraries/${l.id}`, { download_subtitles: e.target.checked }))} /> {DOWNLOAD_LABEL}</label>
                {!!l.download_subtitles && <div className="mt-2 ml-5 space-y-2 text-xs">
                  <div className="flex flex-wrap items-center gap-1.5"><span className="text-muted">Languages</span>
                    {l.subtitle_languages.map(c => <button key={c} type="button" title="Remove this language"
                      aria-label={`Remove ${langName(c)}`} className="inline-flex items-center gap-1 px-2 h-6 rounded border border-line hover:bg-panel2"
                      onClick={() => act(api.patch(`/api/libraries/${l.id}`, { subtitle_languages: l.subtitle_languages.filter(x => x !== c) }))}>
                      {langName(c)} <X size={12} /></button>)}
                    <select className="inp" aria-label="Add a subtitle language" value="" onChange={e =>
                      act(api.patch(`/api/libraries/${l.id}`, { subtitle_languages: [...l.subtitle_languages, e.target.value] }))}>
                      <option value="">Add…</option>
                      {languages?.filter(x => !l.subtitle_languages.includes(x.code)).map(x => <option key={x.code} value={x.code}>{x.name}</option>)}
                    </select></div>
                  <label className="flex items-center gap-2"><input type="checkbox" checked={!!l.allow_hearing_impaired}
                    onChange={e => act(api.patch(`/api/libraries/${l.id}`, { allow_hearing_impaired: e.target.checked }))} /> Include versions for the hard of hearing (with sound descriptions)</label>
                </div>}
              </Card>)
          })}
        </div>}

      {editing && profiles && (
        <EditLibraryDialog
          lib={editing}
          profiles={profiles}
          onSave={async patch => {
            await api.patch(`/api/libraries/${editing.id}`, patch)
            refresh()
          }}
          onClose={() => setEditing(null)}
        />
      )}

      {deleting && (
        <ConfirmDialog
          title={`Remove "${deleting.name}"?`}
          message="This only removes the library from Media Optimizer. Your media files are not touched."
          confirmLabel="Remove library"
          confirmKind="danger"
          onConfirm={() => {
            const id = deleting.id
            setDeleting(null)
            act(api.del(`/api/libraries/${id}`))
          }}
          onCancel={() => setDeleting(null)}
        />
      )}
    </Page>
  )
}

function Field({ label, children, wide }: { label: string; children: React.ReactNode; wide?: boolean }) {
  return <label className={`flex flex-col gap-1 ${wide ? 'md:col-span-2' : ''}`}><span className="text-xs text-muted">{label}</span>{children}</label>
}
