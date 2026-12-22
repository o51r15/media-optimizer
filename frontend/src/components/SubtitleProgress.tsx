import { Clock, LoaderCircle } from 'lucide-react'
import type { ReactNode } from 'react'
import type { Subtitle } from '../api'
import { Bar, Busy } from './ui'
import { STEP, left } from './progressText'

/** How far the check of a subtitle is, in a box that stands out from the text around it. */
export default function SubtitleProgress({ s, title = 'Checking the subtitle', children }: { s?: Subtitle; title?: string; children?: ReactNode }) {
  const waiting = !s || s.status === 'queued'
  const p = s?.progress
  return <div role="status" className="rounded-lg border-2 border-accent bg-accent/15 p-4">
    <div className="flex items-center gap-2.5 text-base font-semibold text-accent">
      {waiting ? <Clock size={18} className="shrink-0" /> : <LoaderCircle size={18} className="shrink-0 animate-spin motion-reduce:animate-none" />}
      <span className="flex-1">{waiting ? 'Waiting for its turn' : title}</span>
      {p?.part != null && <span className="tabular-nums">{Math.round(p.part * 100)}%</span>}</div>
    {!waiting && <div className="mt-3">{p?.part != null ? <Bar value={p.part} max={1} /> : <Busy />}</div>}
    <p className="mt-2 text-sm">{waiting ? 'Another video is being checked first. This one starts by itself.' : <>{STEP[p?.step ?? 'starting']}{p?.eta_s ? <span className="text-muted"> · {left(p.eta_s)}</span> : null}</>}</p>
    {children && <p className="mt-1 text-sm text-muted">{children}</p>}
  </div>
}
