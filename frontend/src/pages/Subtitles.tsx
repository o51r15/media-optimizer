import { Check, RefreshCw, Search, X } from 'lucide-react'
import { useState } from 'react'
import { api, mediaName, type Subtitle, type SubtitleOverview as Overview } from '../api'
import FindSubtitles from '../components/FindSubtitles'
import SubtitleProgress from '../components/SubtitleProgress'
import SubtitleOverview from '../components/SubtitleOverview'
import { SubtitleCredit } from '../components/SubtitleSources'
import { Badge, Button, Empty, ErrorNote, Page } from '../components/ui'
import { SUB_STATUS_LABEL } from '../components/statusLabels'
import { usePoll } from '../components/hooks'

const FILTERS: { status: string; label: string; count?: 'attention' | 'active' | 'done'; about: string; empty?: string }[] = [
  { status: '', label: 'Overview', about: 'What your movies and episodes have now, taken from the library scans. Looking at this page changes nothing.' },
  { status: 'review_required,needs_review,failed', label: 'Needs attention', count: 'attention', about: 'Subtitles that wait for your decision: a corrected one to approve, or one that could not be matched to the speech.',
    empty: 'Nothing needs your attention. A subtitle shows up here when a check needs a decision from you.' },
  { status: 'queued,syncing,applying', label: 'In progress', count: 'active', about: 'Subtitles being downloaded, or compared with the speech. One video at a time; the others wait for their turn.',
    empty: 'Nothing is running. To start, go to the Overview and choose Find subtitles or Check timing.' },
  { status: 'synced,in_sync,reported,rejected,not_found', label: 'Done', count: 'done', about: 'What was checked or added, with the result.',
    empty: 'Nothing is finished yet. Results appear here after you find or check subtitles from the Overview.' },
]

const ORIGIN: Record<string, string> = { online: 'an online search', opensubtitles: 'OpenSubtitles', subsource: 'SubSource', plex: 'Plex', file: 'your own file' }

const clock = (s: number) => {
  const t = Math.round(Math.max(0, s) * 10)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${Math.floor(t / 36000)}:${p(Math.floor(t / 600) % 60)}:${p(Math.floor(t / 10) % 60)}.${t % 10}`
}
const track = (s: Subtitle) => [
  s.language ?? 'unknown language', s.forced ? 'forced' : null,
  s.origin ? `from ${ORIGIN[s.origin] ?? s.origin}` : null, s.kind === 'embedded' ? 'inside the video' : s.path?.split(/[\\/]/).pop(),
].filter(Boolean).join(' · ')

export default function Subtitles() {
  const [filter, setFilter] = useState(FILTERS[0])
  const [err, setErr] = useState<string | null>(null)
  const [finding, setFinding] = useState<number | null>(null)
  const { data, error, refresh } = usePoll(() => filter.status ? api.get<Subtitle[]>(`/api/subtitles?status=${filter.status}`) : Promise.resolve(null), 3000, [filter])
  const { data: counts } = usePoll(() => api.get<Overview>('/api/subtitles/overview?limit=1'), 5000)
  const act = (p: Promise<unknown>) => p.then(() => { setErr(null); refresh() }).catch(e => setErr(String(e.message)))
  return (
    <Page title="Subtitles">
      <div className="flex flex-wrap gap-2 mb-3" role="group" aria-label="Filter">
        {FILTERS.map(f => (
          <button key={f.label} onClick={() => setFilter(f)} aria-pressed={filter === f}
            className={`px-3 h-8 rounded-md border text-sm ${filter === f ? 'border-accent bg-accent/15 text-accent' : 'border-line hover:bg-panel2'}`}>
            {f.label}{!f.count || !counts ? '' : f.count !== 'active' ? ` ${counts.jobs[f.count]}` : ` ${counts.jobs.active - counts.jobs.waiting}${counts.jobs.waiting ? ` · ${counts.jobs.waiting} waiting` : ''}`}</button>))}
      </div>
      <p className="text-sm text-muted mb-4">{filter.about}</p>
      <ErrorNote error={error ?? err} />
      {!filter.status ? <SubtitleOverview onFind={setFinding} refreshKey={finding} /> : !data?.length ? data && <Empty>{filter.empty}</Empty> : (
        <div className="space-y-2">
          {data.map(s => (
            <div key={s.id} className="rounded-lg border border-line bg-panel p-3">
              <div className="flex items-start gap-3">
                <div className="flex-1 min-w-0">
                  <div className="flex items-center gap-2"><span className="font-medium truncate">{mediaName({ ...s, title: s.media_title, path: s.media_path })}</span><Badge status={s.status} label={SUB_STATUS_LABEL[s.status] ?? s.status.replace('_', ' ')} /></div>
                  <div className="text-xs text-muted truncate">{track(s)}{s.cue_count != null ? ` · ${s.cue_count} lines` : ''}</div>
                  {s.progress && <div className="mt-2"><SubtitleProgress s={s} /></div>}
                  {s.message && <div className="text-xs mt-0.5 text-muted break-words">{s.message}</div>}
                </div>
                <div className="flex flex-wrap justify-end gap-1.5 shrink-0">
                  <Button title="Look for another subtitle for this video" onClick={() => setFinding(s.media_id)}><Search size={14} /> Find subtitles</Button>
                  {s.status === 'review_required' && <Button kind="primary" title="Save the corrected subtitle; a replaced file is kept in the recovery folder"
                    onClick={() => act(api.post(`/api/subtitles/${s.id}/approve`))}><Check size={14} /> Approve</Button>}
                  {['review_required', 'needs_review'].includes(s.status) && <Button title="Leave the subtitle as it is"
                    onClick={() => act(api.post(`/api/subtitles/${s.id}/reject`))}><X size={14} /> {s.status === 'review_required' ? 'Reject' : 'Dismiss'}</Button>}
                  {['needs_review', 'failed'].includes(s.status) && !(s.origin === 'file' && s.size_bytes === null) && <Button title="Retry this subtitle"
                    onClick={() => act(api.post(`/api/subtitles/${s.id}/retry`))}><RefreshCw size={14} /> Retry</Button>}
                </div>
              </div>
              {s.status === 'review_required' && s.preview.length > 0 && (
                <table className="mt-2 text-xs">
                  <thead className="text-muted"><tr>
                    <th className="text-left font-medium pr-4">Now</th><th className="text-left font-medium pr-4">Corrected</th>
                    <th className="text-left font-medium">Line</th></tr></thead>
                  <tbody>{s.preview.map((c, i) => <tr key={i}>
                    <td className="pr-4 tabular-nums text-muted">{clock(c.old_s)}</td><td className="pr-4 tabular-nums">{clock(c.new_s)}</td>
                    <td className="break-words">{c.text}</td></tr>)}</tbody>
                </table>)}
            </div>))}
        </div>)}
      <p className="mt-6 text-xs text-muted">A replaced subtitle file is kept in the recovery folder, and tracks inside a video are never changed. <SubtitleCredit /></p>
      {finding && <FindSubtitles mediaId={finding} onClose={() => { setFinding(null); refresh() }} />}
    </Page>
  )
}
