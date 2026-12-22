import { Check, FolderOpen, RefreshCw } from 'lucide-react'
import { useState } from 'react'
import { api, type Server, type Subtitle, type SystemStatus } from '../api'
import { Button, ErrorNote } from './ui'
import { usePoll } from './hooks'

const timing = (s: Subtitle) => s.message?.includes('without comparing') ? 'Not compared with the speech'
  : s.scale !== null && Math.abs(s.scale - 1) >= 0.0005 ? 'Speed corrected to match the speech'
  : s.message?.includes('already matches') ? 'Already matched the speech, so it was not moved'
  : s.message?.includes('too few lines') ? 'Too few lines to compare with the speech. Check it yourself'
  : s.offset_s !== null ? `Moved ${Math.abs(s.offset_s).toFixed(1)} s ${s.offset_s > 0 ? 'later' : 'earlier'} to match the speech` : 'Compared with the speech'

/** What was added, how it was changed and where it is. */
export default function AddedSubtitle({ s, language }: { s: Subtitle; language: string }) {
  const { data: sys } = usePoll(() => api.get<SystemStatus>('/api/system/status'), 0)
  const { data: plex } = usePoll(() => api.get<Server>('/api/integrations/plex'), 0)
  const [busy, setBusy] = useState(false)
  const [asked, setAsked] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const file = s.output_path ?? s.path ?? ''
  const cut = Math.max(file.lastIndexOf('\\'), file.lastIndexOf('/'))
  const warnings = (s.message ?? '').split('\n').slice(1)
  const run = (p: Promise<unknown>, then?: () => void) => {
    setBusy(true); setError(null)
    p.then(then).catch(e => setError((e as Error).message)).finally(() => setBusy(false))
  }
  const rows = [['Chosen', s.release ?? 'No release name'], ['Timing', timing(s)], ['Saved as', file.slice(cut + 1)], ['Folder', file.slice(0, cut)]]
  return <div role="status" className="rounded-lg border border-good/40 bg-good/10 p-3 space-y-3">
    <p className="flex items-center gap-2 font-medium"><Check size={16} className="text-good" /> {language} subtitles were added</p>
    <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">{rows.map(([k, v]) => <div key={k} className="contents">
      <dt className="text-muted">{k}</dt><dd className="min-w-0 break-words [overflow-wrap:anywhere]">{v}</dd></div>)}</dl>
    {warnings.map(w => <p key={w} className="text-warn break-words">{w}</p>)}
    <p>{plex?.key_set ? `Plex will list it as ${language}. ${asked ? 'Plex was asked to look again; give it a minute.' : 'It is asked to look by itself. If the subtitle does not show, press Refresh in Plex.'}` : `Plex lists it as ${language} after its next scan.`}</p>
    <ErrorNote error={error} />
    <div className="flex flex-wrap gap-2">
      {sys?.can_open_files && <Button disabled={busy} onClick={() => run(api.post(`/api/subtitles/${s.id}/open`))}><FolderOpen size={14} /> Open folder</Button>}
      {plex?.key_set && <Button disabled={busy} onClick={() => run(api.post(`/api/subtitles/${s.id}/refresh`), () => setAsked(true))}><RefreshCw size={14} /> Refresh in Plex</Button>}
    </div>
  </div>
}
