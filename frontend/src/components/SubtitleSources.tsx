import { ArrowDown, ArrowUp } from 'lucide-react'
import { type FormEvent, useState } from 'react'
import { api, type SubtitleSource } from '../api'
import MyLanguages from './MyLanguages'
import SecretNote from './SecretNote'
import { Button, Card, ErrorNote } from './ui'
import { usePoll } from './hooks'

const URL = '/api/integrations/subsource'
type SubSource = { key_set: boolean; refused: boolean; ready: boolean; error: string | null }
const ABOUT: Record<string, string> = {
  plex: 'Experimental. Uses your Plex connection above, so no extra account is needed. Only used when you press Find subtitles.',
  opensubtitles: 'Needs a free account, and a key for the app. See the OpenSubtitles box below.',
  subsource: 'Needs a free account and key. See the SubSource box below.',
}
const link = (href: string, text: string) => <a className="text-accent underline" href={href} target="_blank" rel="noreferrer">{text}</a>

/** OpenSubtitles requires this credit wherever its subtitles are searched or picked. */
export function SubtitleCredit() {
  return <span>Subtitles provided by {link('https://opensubtitles.com', 'OpenSubtitles.com')} and {link('https://subsource.net', 'SubSource.net')}</span>
}

/** Where to look for subtitles, in which order, and the key for SubSource. */
export default function SubtitleSources() {
  const { data, error, refresh } = usePoll(() => api.get<SubtitleSource[]>('/api/subtitle-sources'), 10000)
  const { data: site, refresh: again } = usePoll(() => api.get<SubSource>(URL), 10000)
  const [err, setErr] = useState<string | null>(null)
  const [note, setNote] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const act = (p: Promise<unknown>, done = '') => {
    setBusy(true); setNote(null)
    return p.then(() => { setErr(null); setNote(done || null); return true }).catch(e => { setErr(String(e.message)); return false })
      .finally(() => { setBusy(false); refresh(); again() })
  }
  const save = (list: SubtitleSource[]) => act(api.put('/api/subtitle-sources', list.map(({ id, enabled }) => ({ id, enabled }))))
  const move = (i: number, by: number) => {
    const list = [...data!]
    list.splice(i + by, 0, ...list.splice(i, 1))
    save(list)
  }
  const saveKey = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault()
    const form = e.currentTarget
    act(api.put(URL, Object.fromEntries(new FormData(form))), 'Key saved.').then(ok => { if (ok) form.reset() })
  }
  return <div id="subtitle-sources">
    <Card title="My subtitle languages" className="max-w-2xl text-sm mb-4">
      <MyLanguages />
      <p className="mt-2 text-xs text-muted">Only subtitles in these languages are compared with the speech, and the Subtitles page is about them. When a movie has more than 6 subtitle tracks, the Convert screen suggests keeping only these and the forced ones. The first language is used for searching. What a library downloads while converting is set on the Libraries page.</p>
    </Card>
    <Card title="Where to look for subtitles" className="max-w-2xl text-sm mb-4">
      <ErrorNote error={error ?? err} />
      <p className="text-muted mb-3">Used by Find subtitles on a movie, from top to bottom. Sites that are ready can also be used while converting.</p>
      <ul className="rounded-lg border border-line divide-y divide-line">
        {data?.map((s, i) => <li key={s.id} className="flex items-start gap-3 px-3 py-2">
          <input type="checkbox" className="mt-1" aria-label={`Use ${s.name}`} checked={s.enabled} disabled={busy}
            onChange={e => save(data.map(x => x.id === s.id ? { ...x, enabled: e.target.checked } : x))} />
          <div className="flex-1 min-w-0"><span className="font-medium">{s.name}</span> <span className={`text-xs ${s.ready ? 'text-good' : 'text-muted'}`}>{s.ready ? 'Ready' : 'Not set up'}</span>
            <p className="text-xs text-muted">{ABOUT[s.id]}</p></div>
          <Button title={`Move ${s.name} up`} disabled={busy || i === 0} onClick={() => move(i, -1)}><ArrowUp size={14} /></Button>
          <Button title={`Move ${s.name} down`} disabled={busy || i === data.length - 1} onClick={() => move(i, 1)}><ArrowDown size={14} /></Button>
        </li>)}
      </ul>
    </Card>
    {site && <Card title="SubSource" className="max-w-2xl text-sm mb-4">
      <ol className="list-decimal ml-5 mb-3 space-y-1 text-muted">
        <li>Create a free account at {link('https://subsource.net', 'subsource.net')}.</li>
        <li>Open your account dashboard there, go to the API tab and create a key.</li>
        <li>Paste the key here.</li>
      </ol>
      <p role="status" className={`mb-3 ${site.error || site.refused ? 'text-bad' : site.ready ? 'text-good' : 'text-muted'}`}>
        {site.error ?? (site.refused ? 'SubSource refused this key. Enter it again.' : site.ready ? note ?? 'A key is saved.' : 'Not set up.')}</p>
      <form onSubmit={saveKey} className="flex flex-wrap items-end gap-2" autoComplete="off">
        <label className="flex flex-col gap-1 flex-1 min-w-48"><span className="text-xs text-muted">API key</span>
          <input name="key" type="password" required className="inp" autoComplete="new-password" /></label>
        <Button type="submit" kind="primary" disabled={busy}>Save key</Button>
        {site.key_set && <Button disabled={busy} title="Makes one small search with your key" onClick={() => act(api.post(`${URL}/check`), 'The key works.')}>Check key</Button>}
        {site.key_set && <Button kind="danger" disabled={busy} onClick={() => act(api.del(URL))}>Remove key</Button>}
      </form>
      <SecretNote className="mt-2" />
      <p className="mt-2 text-xs text-muted">A free key allows 7,200 requests a day; the site does not count downloads separately.</p>
    </Card>}
  </div>
}
