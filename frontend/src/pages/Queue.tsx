import { ArrowUpToLine, Ban, Copy, FolderOpen, Play, RotateCcw } from 'lucide-react'
import { type ReactNode, useState } from 'react'
import { api, bytes, historyMessage, type Job, mediaName, type SystemStatus } from '../api'
import JobSteps, { JobTimes } from '../components/JobSteps'
import LiveStats from '../components/LiveStats'
import { Badge, Button, Empty, ErrorNote, Page } from '../components/ui'
import { MEANING } from '../components/statusLabels'
import { usePoll } from '../components/hooks'

function FilePath({ job, file, label, canOpen, onError }: { job: Job; file: 'original' | 'converted'; label: string; canOpen: boolean; onError: (m: string | null) => void }) {
  const [copied, setCopied] = useState(false)
  const path = file === 'original' ? job.path : job.output_path
  if (!path) return null
  const open = (how: 'folder' | 'player') => { onError(null); api.post(`/api/jobs/${job.id}/open`, { file, how }).catch(e => onError(String(e.message))) }
  const copy = () => navigator.clipboard.writeText(path).then(() => { setCopied(true); setTimeout(() => setCopied(false), 2000) }).catch(() => onError('The browser did not allow copying. Select the path and copy it by hand.'))
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 py-2">
      <div className="flex-1 min-w-60"><div className="text-xs text-muted">{label} · {bytes(file === 'original' ? job.source_size : job.output_size)}</div>
        {canOpen ? <button type="button" title="Show in Explorer" onClick={() => open('folder')} className="text-left text-accent hover:underline [overflow-wrap:anywhere]">{path}</button>
          : <span className="[overflow-wrap:anywhere]">{path}</span>}</div>
      <div className="flex gap-1.5">
        {canOpen ? <><Button onClick={() => open('folder')}><FolderOpen size={14} /> Open folder</Button><Button onClick={() => open('player')}><Play size={14} /> Play</Button></>
          : <Button onClick={copy}><Copy size={14} /> {copied ? 'Copied' : 'Copy path'}</Button>}</div>
    </div>)
}

export type JobsData = { data: Job[] | null; error: string | null; refresh: () => void }

export function JobList({ url, mode, jobsData, reviewActions }: {
  url: string; mode: 'queue' | 'review' | 'history'; jobsData?: JobsData; reviewActions?: (job: Job) => ReactNode
}) {
  const polled = usePoll(
    () => (jobsData ? Promise.resolve([] as Job[]) : api.get<Job[]>(url)),
    jobsData ? 0 : mode === 'history' ? 10000 : 2000,
  )
  const data = jobsData ? jobsData.data : polled.data
  const error = jobsData ? jobsData.error : polled.error
  const refresh = jobsData ? jobsData.refresh : polled.refresh
  const [err, setErr] = useState<string | null>(null)
  const { data: sys } = usePoll(() => mode === 'review' ? api.get<SystemStatus>('/api/system/status') : Promise.resolve(null), 0)
  const [pending, setPending] = useState(false)
  const act = async (request: () => Promise<unknown>) => {
    if (pending) return
    setPending(true)
    setErr(null)
    try { await request(); refresh() } catch (e) { setErr((e as Error).message) }
    finally { setPending(false) }
  }
  const text = (j: Job) => mode === 'review' ? (j.message ?? '').split('\n').slice(1).join('\n') : historyMessage(j)  // the first line only repeats the sizes
  const CHECK = 'Subtitle check: '
  const TRACKS = 'Subtitle tracks: '
  const HDR = 'HDR: '
  const hdrResult = (j: Job) => j.message?.split('\n').find(l => l.startsWith(HDR))?.slice(HDR.length)
  const trackResult = (j: Job) => j.message?.split('\n').find(l => l.startsWith(TRACKS))?.slice(TRACKS.length)
  const subsResult = (j: Job) => j.message?.split('\n').find(l => l.startsWith(CHECK))?.slice(CHECK.length)
  const rest = (j: Job) => (text(j) ?? '').split('\n').filter(l => !l.startsWith(CHECK) && !l.startsWith(TRACKS) && !l.startsWith(HDR) && !(subsResult(j) && l.startsWith('Subtitles: '))).join('\n')
  if (error && !data?.length) return <div role="alert" className="space-y-2">
    <ErrorNote error={error} />
    <Button onClick={refresh}>Retry loading</Button>
  </div>
  if (!data) return <div role="status" className="text-sm text-muted">Loading {mode === 'queue' ? 'conversion queue' : mode}…</div>
  if (!data.length) return <><ErrorNote error={error ?? err} /><Empty>{mode === 'review' ? 'Nothing waiting for approval.' : mode === 'queue' ? 'The queue is empty.' : 'No finished jobs yet.'}</Empty></>
  return (
    <div className="space-y-2">
      <ErrorNote error={error ?? err} />
      {mode === 'review' && sys && !sys.can_open_files && <p className="text-xs text-muted">The app runs in the background here, so it cannot open windows for you. Copy a path and paste it into Explorer.</p>}
      {data.map(j => (
        <div key={j.id} className="rounded-lg border border-line bg-panel p-3">
          <div className="flex flex-wrap items-center gap-3">
            <span className="text-xs text-muted w-8">#{j.id}</span>
            <div className="flex-1 min-w-52">
              <div className="flex items-center gap-2">
                <span className="font-medium truncate">{mediaName(j)}</span>
                <Badge status={j.status} label={MEANING[j.message?.startsWith('dry run') ? 'tested' : j.status]?.label ?? j.status.replace('_', ' ')} />
              </div>
              <div className="text-xs text-muted truncate">{j.profile_name} · {j.resolution} {j.video_codec} · {bytes(j.source_size)}
                {j.output_size && j.source_size > 0 ? <> → {bytes(j.output_size)} <span className={j.output_size < j.source_size ? 'text-good' : 'text-warn'}>
                  ({j.output_size === j.source_size ? 'same size' : `${Number((100 * Math.abs(j.source_size - j.output_size) / j.source_size).toFixed(2))}% ${j.output_size < j.source_size ? 'smaller' : 'larger'}`})
                </span></> : null}
                {j.engine_version ? ` · ${j.engine_version}` : ''}</div>
              {trackResult(j) && <div className="text-sm mt-1 break-words"><span className="text-muted">Subtitle tracks:</span> {trackResult(j)}</div>}
              {subsResult(j) && <div className="text-sm mt-1 break-words"><span className="text-muted">Subtitles:</span> {subsResult(j)}</div>}
              {hdrResult(j) && <div className="text-sm mt-1 break-words"><span className="text-muted">HDR:</span> {hdrResult(j)}</div>}
              {mode !== 'queue' && <JobTimes job={j} />}
              {rest(j) && !(mode === 'queue' && ['verifying', 'replacing'].includes(j.status)) && <div className="text-xs mt-0.5 text-muted break-words whitespace-pre-line">{rest(j)}</div>}
            </div>
            <div className="flex gap-1.5 shrink-0">
              {mode === 'queue' && j.status === 'queued' && j.id !== data.find(x => x.status === 'queued')?.id &&
                <Button disabled={pending} title="Move to top" onClick={() => act(() => api.post(`/api/jobs/${j.id}/move`, { before_job_id: data.find(x => x.status === 'queued')?.id }))}><ArrowUpToLine size={14} /></Button>}
              {mode === 'review' && reviewActions?.(j)}
              {mode === 'queue' && j.status !== 'replacing' &&
                <Button disabled={pending} kind="danger" title="Cancel" onClick={() => act(() => api.post(`/api/jobs/${j.id}/cancel`))}><Ban size={14} /></Button>}
              {mode === 'history' && (j.replacement_state === 'deferred' || j.replacement_state === 'pending') ?
                <Button disabled={pending} onClick={() => {
                  if (window.confirm('Have you inspected the video and preserved its backups? This closes recovery for this job and stops automatic retries.')) {
                    act(() => api.post(`/api/jobs/${j.id}/resolve?inspected=true`))
                  }
                }}>Mark recovery resolved</Button> : mode === 'history' && ['failed', 'cancelled', 'rejected'].includes(j.status) &&
                <Button disabled={pending} title="Retry" onClick={() => act(() => api.post(`/api/jobs/${j.id}/retry`))}><RotateCcw size={14} /> Retry</Button>}
            </div>
          </div>
          {mode === 'review' && !j.content_verified && <p className="mt-2 text-sm text-warn">
            This conversion was made before content checks were saved. Dismiss this job and convert again to enable approval. Both files will stay in place.
          </p>}
          {mode === 'review' && sys && <div className="mt-2 border-t border-line divide-y divide-line text-sm">
            <FilePath job={j} file="original" label="Original" canOpen={sys.can_open_files} onError={setErr} />
            <FilePath job={j} file="converted" label="Converted" canOpen={sys.can_open_files} onError={setErr} /></div>}
          {['preparing', 'converting', 'verifying', 'replacing'].includes(j.status) && <JobSteps job={j} onDone={refresh} onError={setErr} />}
        </div>))}
    </div>
  )
}

export default function Queue() {
  const { data: sys, refresh } = usePoll(() => api.get<SystemStatus>('/api/system/status'), 5000)
  const paused = !!sys?.paused
  const waiting = paused ? 'Processing is paused. A conversion that was already running finishes.' : sys?.held ? `Conversions wait: ${sys.held}.`
    : sys && !sys.in_schedule ? 'New conversions wait for the processing hours chosen on the Settings page.' : null
  return (
    <Page title="Conversion Queue" actions={<Button onClick={() => api.post(`/api/system/pause?paused=${!paused}`).then(refresh)}>
      {paused ? 'Resume processing' : 'Pause processing'}</Button>}>
      <LiveStats className="mb-5" />
      {waiting && <div role="status" className="mb-4 rounded border border-warn/40 bg-warn/10 text-warn text-sm px-3 py-2">{waiting}</div>}
      <JobList url="/api/queue?status=queued,preparing,converting,verifying,replacing" mode="queue" />
    </Page>
  )
}
