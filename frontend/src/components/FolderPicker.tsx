import { ChevronRight, CornerLeftUp, Folder, HardDrive, Network, Plus } from 'lucide-react'
import { useEffect, useState } from 'react'
import { api } from '../api'
import { Button, ErrorNote } from './ui'

export type Kind = 'movies' | 'tv' | 'other'
export type PickedFolder = { path: string; name: string; kind: Kind | null }
type Entry = PickedFolder & { network?: boolean }
type Listing = { path: string | null; name?: string; kind?: Kind | null; parent: string | null; folders: Entry[]; parts: PickedFolder[] }

/** Browse the folders of the computer the app runs on. The browser itself cannot do this. */
export default function FolderPicker({ onPick, picked = [], verb = 'Add', single = false }: {
  onPick: (folders: PickedFolder[]) => void; picked?: string[]; verb?: string; single?: boolean
}) {
  const [at, setAt] = useState<Listing | null>(null)
  const [busy, setBusy] = useState(true)
  const [err, setErr] = useState<string | null>(null)
  const load = async (path: string | null) => {
    setBusy(true)
    try { const r = await api.post<Listing>('/api/folders', { path }); setErr(null); return r }
    catch (e) { setErr(String((e as Error).message)); return null } finally { setBusy(false) }
  }
  const open = async (path: string | null) => { const r = await load(path); if (r) setAt(r) }
  useEffect(() => {
    let current = true
    api.post<Listing>('/api/folders', { path: null })
      .then(r => { if (current) setAt(r) })
      .catch(e => { if (current) setErr(String(e.message)) })
      .finally(() => { if (current) setBusy(false) })
    return () => { current = false }
  }, [])
  const pick = async (f: PickedFolder) => {
    const inside = await load(f.path)  // also proves that the app may open it
    if (inside) onPick(inside.parts.length && !single ? inside.parts : [{ path: inside.path!, name: f.name, kind: f.kind }])
  }
  const [typed, setTyped] = useState('')
  const go = () => { if (typed.trim()) open(typed.trim()) }
  const has = (p: string) => picked.some(x => x.toLowerCase() === p.toLowerCase())
  return (
    <div className="rounded-lg border border-line bg-bg text-sm">
      <div className="flex items-center gap-2 px-2 py-1.5 border-b border-line min-h-11">
        {at?.path && <Button title="Go up one folder" disabled={busy} onClick={() => open(at.parent)}><CornerLeftUp size={14} /> Up</Button>}
        <span className="flex-1 min-w-0 truncate px-1" title={at?.path ?? undefined}>{at?.path ?? 'Drives on this computer'}</span>
        {at?.path && <Button kind="primary" disabled={busy || has(at.path)} onClick={() => pick({ path: at.path!, name: at.name!, kind: at.kind ?? null })}>
          {has(at.path) ? 'Added' : `${verb} this folder`}</Button>}
      </div>
      <ul className="h-52 overflow-auto" aria-label="Folders" aria-busy={busy}>
        {at?.folders.map(f => <li key={f.path} className="flex items-center gap-2 pr-2 hover:bg-panel2">
          <button type="button" disabled={busy} title={`Open ${f.name}`} onClick={() => open(f.path)} className="flex-1 min-w-0 flex items-center gap-2 px-3 h-9 text-left">
            {f.network ? <Network size={15} className="text-muted shrink-0" /> : at.path ? <Folder size={15} className="text-muted shrink-0" /> : <HardDrive size={15} className="text-muted shrink-0" />}
            <span className="truncate">{f.name}</span><ChevronRight size={14} className="text-muted shrink-0" /></button>
          {at.path && <button type="button" disabled={busy || has(f.path)} onClick={() => pick(f)} aria-label={`${verb} ${f.name}`}
            className="inline-flex items-center gap-1 px-2 h-7 rounded border border-line hover:bg-panel disabled:opacity-40">{has(f.path) ? 'Added' : <><Plus size={13} /> {verb}</>}</button>}
        </li>)}
        {at && !at.folders.length && <li className="px-3 py-6 text-center text-muted">No folders in here.</li>}
      </ul>
      <div className="flex gap-2 p-2 border-t border-line">{/* not a form: this can sit inside one */}
        <input value={typed} onChange={e => setTyped(e.target.value)} onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); go() } }} className="inp flex-1 min-w-0" aria-label="Folder address" placeholder="Or paste a folder address, such as D:\Movies or \\Server\Movies" />
        <Button disabled={busy || !typed.trim()} onClick={go}>Open</Button>
      </div>
      {err && <div className="px-2" role="alert"><ErrorNote error={err} /></div>}
    </div>
  )
}
