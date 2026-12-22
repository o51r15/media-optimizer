import { type FormEvent, useState } from 'react'
import { api, type ArrFolder, type Server } from '../api'
import SecretNote from './SecretNote'
import { Button, Card, ErrorNote } from './ui'
import { useServer } from './hooks'

const PORT = { radarr: 7878, sonarr: 8989 }
const when = (s: number) => new Date(s * 1000).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })

export function ServerStatus({ s }: { s: Server }) {
  const [tone, text] = s.last_error ? ['text-bad', s.last_error[0].toUpperCase() + s.last_error.slice(1) + '.']
    : !s.url || !s.key_set ? ['text-muted', 'Not set up.']
      : s.last_ok ? ['text-good', `Connected${s.version ? ` to version ${s.version}` : ''}. Last answer ${when(s.last_ok)}.`]
        : ['text-warn', 'Saved, but not tested yet.']
  return <p className={`mb-3 ${tone}`} role="status">{text}</p>
}

/** Address and key of one of the user's own servers. */
export function ServerForm({ s, busy, keyLabel, hint, port, onSave }: {
  s: Server; busy: boolean; keyLabel: string; hint: string; port: number; onSave: (body: unknown) => Promise<boolean>
}) {
  const save = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault()
    const form = e.currentTarget
    const f = new FormData(form)
    onSave({ url: f.get('url'), key: f.get('key') || null }).then(ok => {
      if (ok) (form.elements.namedItem('key') as HTMLInputElement).value = ''
    })
  }
  return (
    <form onSubmit={save} className="grid grid-cols-1 md:grid-cols-2 gap-3" autoComplete="off">
      <label className="flex flex-col gap-1"><span className="text-xs text-muted">Address</span>
        <input name="url" required className="inp" defaultValue={s.url ?? ''} placeholder={`http://192.168.1.10:${port}`} /></label>
      <label className="flex flex-col gap-1"><span className="text-xs text-muted">{keyLabel}</span>
        <input name="key" type="password" required={!s.key_set} className="inp" autoComplete="new-password"
          placeholder={s.key_set ? 'Saved. Leave empty to keep it.' : ''} /></label>
      <SecretNote className="md:col-span-2" />
      <p className="md:col-span-2 text-xs text-muted">{hint}</p>
      <div className="md:col-span-2"><Button type="submit" kind="primary" disabled={busy}>Save</Button></div>
    </form>
  )
}

export default function ArrCard({ app }: { app: 'radarr' | 'sonarr' }) {
  const { url, data: s, error, busy, act } = useServer(app)
  const [folders, setFolders] = useState<ArrFolder[] | null>(null)
  const [password, setPassword] = useState<string | null>(null)
  const [note, setNote] = useState<string | null>(null)
  if (!s) return null
  const ready = !!s.url && s.key_set
  const loadFolders = () => api.get<ArrFolder[]>(`${url}/folders`).then(setFolders)
  const match = (e: FormEvent<HTMLFormElement>, remote: string) => {
    e.preventDefault()
    const submitter = (e.nativeEvent as SubmitEvent).submitter as HTMLButtonElement | null
    const local = new FormData(e.currentTarget).get('local')
    act(api.post(`${url}/folders`, { remote, local, add_library: submitter?.value === 'add' }).then(loadFolders))
  }
  return (
    <Card title={s.name} className="max-w-2xl text-sm mb-4">
      <p className="text-muted mb-3">{app === 'radarr' ? 'Movie titles and years' : 'Show names and episode numbers'} come from {s.name} instead of file names, and {s.name} is told when a file is replaced.</p>
      <ErrorNote error={error} />
      <ServerStatus s={s} />
      {ready && <div className="flex flex-wrap gap-2 mb-4">
        <Button disabled={busy} onClick={() => act(api.post(`${url}/test`))}>Test connection</Button>
        <Button disabled={busy} onClick={() => act(api.post<{ changed: number }>(`${url}/names`).then(r => setNote(`${r.changed} file name${r.changed === 1 ? '' : 's'} corrected.`)))}>Read titles now</Button>
        <Button kind="danger" disabled={busy} onClick={() => { if (confirm(`Remove the connection to ${s.name}? Libraries and media stay.`)) act(api.del(url).then(() => { setFolders(null); setPassword(null); setNote(null) })) }}>Remove</Button>
      </div>}
      {note && <p className="mb-3 text-muted" role="status">{note}</p>}
      <ServerForm key={s.url ?? ''} s={s} busy={busy} port={PORT[app]} keyLabel="API key"
        hint={`In ${s.name}: Settings, General, API Key.`} onSave={body => act(api.put(url, body))} />

      {ready && <div className="mt-4 pt-4 border-t border-line">
        <div className="flex items-center justify-between gap-3"><h3 className="font-semibold">Folders</h3>
          <Button disabled={busy} onClick={() => act(loadFolders())}>{folders ? 'Reload' : 'Show folders'}</Button></div>
        <p className="text-xs text-muted mt-1">{s.name} may know a folder by another name than this computer does, so enter where each one is here.</p>
        {folders?.length === 0 && <p className="mt-3 text-muted">{s.name} has no root folders.</p>}
        {folders?.map(f => (
          <form key={f.remote + f.local} onSubmit={e => match(e, f.remote)} className="mt-3">
            <label className="flex flex-col gap-1"><span className="text-xs text-muted break-all">{f.remote} in {s.name} is here:</span>
              <input name="local" required className="inp" defaultValue={f.local ?? ''} placeholder="\\NAS\Movies or H:\Movies" /></label>
            <div className="flex flex-wrap items-center gap-2 mt-2">
              <Button type="submit" disabled={busy}>Save folder</Button>
              {f.library ? <span className="text-xs text-good">In library "{f.library}"</span>
                : <button type="submit" value="add" disabled={busy} className="inline-flex items-center px-3 h-8 rounded-md border border-line hover:bg-panel2 text-sm disabled:opacity-40">Save and add as library</button>}
            </div>
          </form>))}
      </div>}

      {ready && <div className="mt-4 pt-4 border-t border-line">
        <h3 className="font-semibold">Messages from {s.name}</h3>
        <p className="text-xs text-muted mt-1">Optional. {s.name} can announce each finished import, so the file is picked up at once. This works only if {s.name} runs on this computer. For a server elsewhere, use "Watch this folder for new files" on the Libraries page.</p>
        <p className="mt-3">In {s.name}: Settings, Connect, add a <b>Webhook</b>, choose <b>On File Import</b> and <b>On File Upgrade</b>, method POST, with:</p>
        <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
          <dt className="text-muted">URL</dt><dd className="break-all select-all">{location.origin}/api/webhooks/{app}</dd>
          <dt className="text-muted">Username</dt><dd className="select-all">mediaopt</dd>
          <dt className="text-muted">Password</dt><dd className="break-all select-all">{password ?? (s.webhook_set ? 'Already made. Make a new one to see it.' : 'Not made yet.')}</dd>
        </dl>
        <div className="flex flex-wrap items-center gap-3 mt-3">
          <Button disabled={busy} onClick={() => { if (!s.webhook_set || confirm(`The old password stops working. Make a new one?`)) act(api.post<{ password: string }>(`${url}/webhook-password`).then(r => setPassword(r.password))) }}>{s.webhook_set ? 'Make a new password' : 'Make a password'}</Button>
          <SecretNote />
          {s.webhook_last && <span className="text-xs text-muted">Last message: {s.webhook_last.event || 'unknown'}, {when(s.webhook_last.at)}</span>}
        </div>
      </div>}
    </Card>
  )
}
