import { Copy, FileUp, Pencil, Plus, Trash2 } from 'lucide-react'
import { type ChangeEvent, useRef, useState } from 'react'
import { api, type Profile } from '../api'
import ConfirmDialog from '../components/ConfirmDialog'
import ProfileEditor from '../components/ProfileEditor'
import { Button, Card, ErrorNote, Page } from '../components/ui'
import { type Draft, FORMATS, NEW_PROFILE, toDraft } from '../components/profileSettings'
import { usePoll } from '../components/hooks'

type Full = Profile & Record<string, unknown> & { builtin: boolean; used_by: string[] }
type Imported = { profile: Partial<Draft>; notes: string[] }
type Editing = { draft: Draft; key?: string; notes?: string[] }

export default function Profiles() {
  const { data, error, refresh } = usePoll(() => api.get<Full[]>('/api/profiles'), 0)
  const [err, setErr] = useState<string | null>(null)
  const [editing, setEditing] = useState<Editing | null>(null)
  const [found, setFound] = useState<Imported[] | null>(null)
  const [deleting, setDeleting] = useState<Full | null>(null)
  const file = useRef<HTMLInputElement>(null)

  const open = (e: Editing) => { setErr(null); setFound(null); setEditing(e) }
  const openImported = (x: Imported) => open({ draft: toDraft(x.profile), notes: x.notes })
  const readFile = async (e: ChangeEvent<HTMLInputElement>) => {
    const f = e.target.files?.[0]
    e.target.value = ''
    if (!f) return
    try {
      let content: unknown
      try { content = JSON.parse(await f.text()) } catch { throw new Error('This is not a HandBrake preset file. Export one from HandBrake as a .json file.') }
      const list = await api.post<Imported[]>('/api/profiles/import', { content })
      if (list.length === 1) openImported(list[0])
      else { setErr(null); setFound(list) }
    } catch (x) { setErr((x as Error).message) }
  }
  const remove = (p: Full) => {
    api.del(`/api/profiles/${p.key}`).then(() => { setErr(null); refresh() }).catch(x => setErr(String(x.message)))
  }
  if (editing) return (
    <Page title={editing.key ? 'Edit profile' : 'New profile'}>
      <ProfileEditor initial={editing.draft} editKey={editing.key} notes={editing.notes}
        onCancel={() => setEditing(null)} onDone={() => { setEditing(null); refresh() }} />
    </Page>)

  const card = (p: Full) => (
    <Card key={p.key} className="flex flex-col">
      <h3 className="font-semibold break-words">{p.name}</h3>
      <div className="text-sm text-muted mb-2">{p.description}</div>
      {p.codec ? <div className="text-xs text-muted space-y-0.5">
        <div>Format <b className="text-fg">{FORMATS[p.codec as keyof typeof FORMATS]}</b> · quality RF {String(p.quality)} on the processor, CQ {String(p.hw_quality)} on the graphics card</div>
        <div>Speed {String(p.encoder_preset)}{p.max_height ? ` · at most ${p.max_height}p` : p.max_width ? ` · at most ${p.max_width} wide` : ''}{p.tune ? ` · tuned for ${p.tune}` : ''}</div>
        {p.used_by.length > 0 && <div>Used by {p.used_by.join(', ')}</div>}
      </div> : null}
      {p.codec ? <div className="flex gap-2 mt-auto pt-3">
        {!p.builtin && <Button onClick={() => open({ draft: toDraft(p), key: p.key })}><Pencil size={14} /> Edit</Button>}
        <Button onClick={() => open({ draft: { ...toDraft(p), name: `${p.name} (copy)`.slice(0, 60) }, notes: p.tune ? [`The special tuning for ${p.tune} is not part of the copy.`] : undefined })}><Copy size={14} /> Duplicate</Button>
        {!p.builtin && <Button kind="danger" title={`Delete ${p.name}`} aria-label={`Delete ${p.name}`} onClick={() => setDeleting(p)}><Trash2 size={14} /></Button>}
      </div> : null}
    </Card>)
  const own = data?.filter(p => !p.builtin) ?? []
  const grid = 'grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4'
  return (
    <Page title="Quality Profiles" actions={<>
      <input ref={file} type="file" accept=".json,application/json" className="hidden" aria-label="HandBrake preset file" onChange={readFile} />
      <Button onClick={() => file.current?.click()}><FileUp size={14} /> Import<span className="hidden sm:inline"> from HandBrake</span></Button>
      <Button kind="primary" onClick={() => open({ draft: NEW_PROFILE })}><Plus size={14} /> New profile</Button></>}>
      <ErrorNote error={error ?? err} />
      {found && <Card title="Choose a preset to import" className="mb-4 text-sm">
        <ul className="space-y-2">{found.map((x, i) => <li key={i} className="flex items-center justify-between gap-3">
          <span className="min-w-0 truncate">{x.profile.name}</span><Button onClick={() => openImported(x)}>Open</Button></li>)}</ul>
        <div className="mt-3"><Button onClick={() => setFound(null)}>Cancel</Button></div></Card>}
      <p className="text-sm text-muted mb-4">A profile decides how videos are converted. Choose one for each library. All of them aim for a quality, never a fixed file size.</p>
      {own.length > 0 && <><h2 className="font-semibold mb-3">Your profiles</h2><div className={`${grid} mb-6`}>{own.map(card)}</div></>}
      <h2 className="font-semibold mb-3">Built in</h2>
      <div className={grid}>{data?.filter(p => p.builtin).map(card)}</div>
      {deleting && (
        <ConfirmDialog
          title={`Delete "${deleting.name}"?`}
          message="Converted videos are not affected. Any library using this profile must be switched first."
          confirmLabel="Delete profile"
          confirmKind="danger"
          onConfirm={() => {
            const p = deleting
            setDeleting(null)
            remove(p)
          }}
          onCancel={() => setDeleting(null)}
        />
      )}
    </Page>
  )
}
