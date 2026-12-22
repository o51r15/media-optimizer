import { Check, FastForward } from 'lucide-react'
import { api, type Job } from '../api'
import { Bar, Busy, Button } from './ui'
import { left } from './progressText'

const NAMES = { prepare: 'Prepare', subtitles: 'Check subtitles', convert: 'Convert', verify: 'Verify', save: 'Save' }
const clock = (s: number) => {
  const n = Math.round(s), h = Math.floor(n / 3600), m = Math.floor((n % 3600) / 60), two = (x: number) => String(x).padStart(2, '0')
  return h ? `${h}:${two(m)}:${two(n % 60)}` : `${m}:${two(n % 60)}`
}
const total = (job: Job) => job.steps.reduce((sum, s) => sum + s.seconds, 0)

/** How long a finished conversion took: "Convert 30:30 · Verify 8:54 · Total 47:01". */
export function JobTimes({ job }: { job: Job }) {
  const steps = job.steps.filter(s => s.seconds >= 1)
  if (!steps.length) return null
  return <div className="text-sm mt-1 break-words tabular-nums"><span className="text-muted">Time taken:</span> {steps.map(s => `${NAMES[s.name]} ${clock(s.seconds)}`).join(' · ')}{steps.length > 1 && <> · <span className="font-medium">Total {clock(total(job))}</span></>}</div>
}

/** Where a running conversion is: the steps, how far the current one is, and the time left for it. */
export default function JobSteps({ job, onDone, onError }: { job: Job; onDone?: () => void; onError?: (m: string) => void }) {
  const steps = ['Prepare', ...(job.checks_subtitles || job.checking || job.steps.some(s => s.name === 'subtitles') ? ['Check subtitles'] : []), 'Convert', 'Verify', 'Save', ...(job.asks_first && job.status !== 'replacing' ? ['Your approval'] : [])]
  const running = job.steps.find(s => s.running)
  const now = running ? NAMES[running.name] : job.checking ? 'Check subtitles' : ({ preparing: 'Prepare', converting: 'Convert' } as Record<string, string>)[job.status] ?? 'Verify'
  const at = steps.indexOf(now)
  const measured = job.progress > 0  // nothing yet, or nothing to count: the bar moves to show that it is busy
  const doing = now === 'Check subtitles' ? 'Comparing the subtitles with the speech' : now === 'Prepare' ? 'Getting ready'
    : job.message?.startsWith('encoding') ? (job.fps ? `${job.fps} fps` : 'Starting') : job.message?.split('\n')[0]
  const took = (label: string) => { const s = job.steps.find(x => NAMES[x.name] === label); return s && s.seconds >= 1 ? clock(s.seconds) : '' }
  const skip = () => api.post(`/api/jobs/${job.id}/skip-subtitle-check`).then(onDone).catch(e => onError?.(String(e.message)))
  return <div className="mt-2.5">
    <ol className="flex flex-wrap items-center gap-x-4 gap-y-1 mb-2 text-xs" aria-label="Steps">
      {steps.map((s, i) => <li key={s} aria-current={i === at ? 'step' : undefined} className={`inline-flex items-center gap-1.5 ${i === at ? 'font-medium text-fg' : 'text-muted'}`}>
        <span className={`grid place-items-center w-4.5 h-4.5 rounded-full border text-[10px] tabular-nums ${i < at ? 'border-good/60 text-good' : i === at ? 'border-accent bg-accent/15 text-accent' : 'border-line'}`}>{i < at ? <Check size={10} aria-label="done" /> : i + 1}</span>{s}{took(s) && <span className="font-normal text-muted tabular-nums">{took(s)}</span>}</li>)}
    </ol>
    {measured ? <Bar value={job.progress} max={100} /> : <Busy />}
    <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted mt-1">
      <span className="tabular-nums">{[measured && `${job.progress.toFixed(1)}%`, doing].filter(Boolean).join(' · ')}</span>
      <span className="flex items-center gap-3 tabular-nums">{[measured && left(job.eta_s), total(job) >= 1 && `${clock(total(job))} so far`].filter(Boolean).join(' · ')}
        {job.checking && onDone && <Button kind="highlight" title="Starts converting now. Your own subtitles are not changed." onClick={skip}><FastForward size={14} /> Skip subtitle check</Button>}</span></div>
  </div>
}
