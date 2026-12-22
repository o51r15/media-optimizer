import { useEffect, useState, type FormEvent } from 'react'
import { useLocation } from 'react-router-dom'
import { api, type OpenSubtitles } from '../api'
import ArrCard from '../components/ArrCard'
import MediaServerCard from '../components/MediaServerCard'
import ProcessingCards from '../components/ProcessingCards'
import RunCard from '../components/RunCard'
import SecretNote from '../components/SecretNote'
import SubtitleSources, { SubtitleCredit } from '../components/SubtitleSources'
import { Button, Card, ErrorNote, Page } from '../components/ui'
import { openSetup } from '../components/setupEvent'
import { usePoll } from '../components/hooks'

const URL = '/api/integrations/opensubtitles'

function state(s: OpenSubtitles): [string, string] {
  if (s.error) return ['text-bad', s.error]
  if (!s.app_key_set) return ['text-warn', 'This copy of the app has no OpenSubtitles key yet. The setup steps are in docs/OPENSUBTITLES.md.']
  if (s.login_refused) return ['text-bad', 'OpenSubtitles refused this username and password. Enter them again.']
  if (!s.ready) return ['text-muted', 'Not set up. Enter your OpenSubtitles.com account below.']
  return ['text-good', `Set up for ${s.username}.`]
}

export default function Settings() {
  const { data, error, refresh } = usePoll(() => api.get<OpenSubtitles>(URL), 10000)
  const [err, setErr] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const act = (p: Promise<unknown>) => {
    setBusy(true)
    return p.then(() => { setErr(null); return true }).catch(e => { setErr(String(e.message)); return false })
      .finally(() => { setBusy(false); refresh() })
  }
  const save = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault()
    const form = e.currentTarget
    act(api.put(URL, Object.fromEntries(new FormData(form)))).then(ok => { if (ok) form.reset() })
  }
  const q = data?.quota
  const { hash } = useLocation()
  useEffect(() => { if (hash && data) document.querySelector(hash)?.scrollIntoView() }, [hash, !data])  // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <Page title="Settings" actions={<Button title="Choose folders step by step. Your current libraries stay." onClick={openSetup}>Run setup again</Button>}>
      <ErrorNote error={error ?? err} />
      <RunCard />
      <h2 className="text-base font-semibold mb-3">Processing</h2>
      <ProcessingCards />
      <h2 className="text-base font-semibold mb-3">Integrations</h2>
      <ArrCard app="radarr" />
      <ArrCard app="sonarr" />
      <MediaServerCard app="plex" />
      <MediaServerCard app="jellyfin" />
      <SubtitleSources />
      {data && <Card title="OpenSubtitles" className="max-w-2xl text-sm">
        <p className="text-muted mb-3">Finds missing subtitles, and keeps one only if it matches the speech. Turn it on for each library on the Libraries page. <SubtitleCredit /></p>
        <p className={`mb-3 ${state(data)[0]}`} role="status">{state(data)[1]}</p>
        {data.password_set && <div className="flex flex-wrap items-center gap-3 mb-4">
          <span>Downloads left today: <b className="tabular-nums">{q?.remaining ?? 'not checked yet'}{q?.remaining != null && q.allowed ? ` of ${q.allowed}` : ''}</b>
            {q?.remaining != null && <span className="text-muted"> · resets {new Date(q.reset_at * 1000).toLocaleString([], { weekday: 'short', hour: 'numeric', minute: '2-digit' })}</span>}</span>
          <Button disabled={busy || !data.ready} title="Sign in and read the remaining downloads. Uses none of them." onClick={() => act(api.post(`${URL}/check`))}>Check account</Button>
          <Button kind="danger" disabled={busy} onClick={() => act(api.del(URL))}>Remove account</Button>
        </div>}
        <form onSubmit={save} className="grid grid-cols-1 md:grid-cols-2 gap-3" autoComplete="off">
          <label className="flex flex-col gap-1"><span className="text-xs text-muted">Username</span>
            <input name="username" required className="inp" autoComplete="off" /></label>
          <label className="flex flex-col gap-1"><span className="text-xs text-muted">Password</span>
            <input name="password" type="password" required className="inp" autoComplete="new-password" /></label>
          <SecretNote className="md:col-span-2" />
          <div className="md:col-span-2"><Button type="submit" kind="primary" disabled={busy}>Save account</Button></div>
        </form>
        <label className="flex items-center gap-2 mt-4 pt-4 border-t border-line">Most downloads to try per title
          <select className="inp" value={data.max_candidates} disabled={busy}
            onChange={e => act(api.put('/api/settings/opensubtitles_max_candidates', { value: Number(e.target.value) }))}>
            {Array.from({ length: 10 }, (_, i) => <option key={i} value={i + 1}>{i + 1}</option>)}
          </select></label>
      </Card>}
    </Page>
  )
}
