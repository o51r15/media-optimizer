import { type FormEvent, useState } from 'react'
import { api, type ArrFolder } from '../api'
import { ServerForm, ServerStatus } from './ArrCard'
import { Button, Card, ErrorNote } from './ui'
import { useServer } from './hooks'

const INFO = {
  plex: { port: 32400, key: 'Plex token', hint: 'Plex Support explains how to find it under "Finding an authentication token / X-Plex-Token".' },
  jellyfin: { port: 8096, key: 'API key', hint: 'In Jellyfin: Dashboard, API Keys.' },
}

export default function MediaServerCard({ app }: { app: 'plex' | 'jellyfin' }) {
  const { url, data: s, error, busy, act } = useServer(app)
  const [folders, setFolders] = useState<ArrFolder[] | null>(null)
  if (!s) return null
  const ready = !!s.url && s.key_set
  const load = () => api.get<ArrFolder[]>(`${url}/folders`).then(setFolders)
  const match = (e: FormEvent<HTMLFormElement>, remote: string) => {
    e.preventDefault()
    act(api.post(`${url}/folders`, { remote, local: new FormData(e.currentTarget).get('local') }).then(load))
  }
  return (
    <Card title={s.name} className="max-w-2xl text-sm mb-4">
      <p className="text-muted mb-3">{s.name} is asked to look at a folder again after a file in it is replaced.</p>
      <ErrorNote error={error} />
      <ServerStatus s={s} />
      {ready && <div className="flex flex-wrap gap-2 mb-4">
        <Button disabled={busy} onClick={() => act(api.post(`${url}/test`))}>Test connection</Button>
        <Button kind="danger" disabled={busy} onClick={() => { if (confirm(`Remove the connection to ${s.name}?`)) act(api.del(url).then(() => setFolders(null))) }}>Remove</Button>
      </div>}
      <ServerForm key={s.url ?? ''} s={s} busy={busy} port={INFO[app].port} keyLabel={INFO[app].key} hint={INFO[app].hint}
        onSave={body => act(api.put(url, body))} />
      {ready && <div className="mt-4 pt-4 border-t border-line">
        <div className="flex items-center justify-between gap-3"><h3 className="font-semibold">Folders</h3>
          <Button disabled={busy} onClick={() => act(load())}>{folders ? 'Reload' : 'Show folders'}</Button></div>
        <p className="text-xs text-muted mt-1">{s.name} may know a folder by another name than this computer does.{app === 'plex' ? ' The app finds out by itself where it can.' : ''}</p>
        {!folders && s.mappings.map(m => <p key={m.remote} className="mt-3 break-all">
          <span className="text-muted">{s.name} sees</span> {m.remote} <span className="text-muted">→ this computer</span> {m.local}</p>)}
        {folders?.length === 0 && <p className="mt-3 text-muted">{s.name} has no movie or TV folders.</p>}
        {folders?.map(f => (
          <form key={f.remote + f.local} onSubmit={e => match(e, f.remote)} className="mt-3">
            <label className="flex flex-col gap-1"><span className="text-xs text-muted break-all">{s.name} sees <b className="text-fg">{f.remote}</b>. On this computer that is:</span>
              <span className="flex gap-2"><input name="local" required className="inp flex-1 min-w-0" defaultValue={f.local ?? ''} placeholder="\\NAS\Movies or H:\Movies" />
                <Button type="submit" disabled={busy}>Save folder</Button></span></label>
            {!f.local && <p className="text-xs text-warn mt-1">Not found on this computer. Enter where it is, if you use it here.</p>}
          </form>))}
      </div>}
    </Card>
  )
}
