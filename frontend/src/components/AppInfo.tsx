import { ArrowUpCircle, BookOpen, CircleUserRound, ExternalLink, Gauge, Info, X } from 'lucide-react'
import { useId, useRef, useState, type ReactNode } from 'react'
import { api } from '../api'
import { author, releases, releaseStatus, repository, type UpdateStatus } from '../releases'
import { Button } from './ui'

function ProjectLink({ href, children }: { href: string; children: ReactNode }) {
  return <a href={href} target="_blank" rel="noopener noreferrer"
    className="flex items-center gap-2.5 rounded-lg border border-line px-3 py-2.5 hover:bg-panel2 hover:border-accent">
    {children}<ExternalLink size={14} className="ml-auto text-muted" />
  </a>
}

export default function AppInfo({ version, updates = { daily: true }, refresh }: {
  version: string; updates: UpdateStatus; refresh: () => void
}) {
  const title = useId()
  const dialog = useRef<HTMLDialogElement>(null)
  const [about, setAbout] = useState(false)
  const [progress, setProgress] = useState('')
  const busy = !!progress
  const [problem, setProblem] = useState('')
  const [manual, setManual] = useState<UpdateStatus | null>(null)
  const status = manual && (manual.attempted_at ?? 0) > (updates.attempted_at ?? 0) ? manual : updates
  const result = releaseStatus(version, status)
  const available = !!result.release

  const change = async (enabled?: boolean) => {
    setProgress(enabled === undefined ? 'Checking GitHub…' : 'Saving preference…')
    setProblem('')
    try {
      if (enabled === undefined) {
        setManual(await api.post<UpdateStatus>('/api/system/check-updates'))
      } else {
        await api.put('/api/settings/daily_update_checks', { value: enabled })
      }
      refresh()
    } catch {
      setProblem('Could not contact Media Optimizer. Try again.')
    } finally { setProgress('') }
  }
  const open = (showAbout: boolean) => {
    setAbout(showAbout)
    setProblem('')
    if (!showAbout && !status.attempted_at && !busy) void change()
    dialog.current?.showModal()
  }
  const close = () => dialog.current?.close()

  return <>
    <div className="grid grid-cols-2 gap-2 text-xs font-medium">
      <button type="button" aria-haspopup="dialog" onClick={() => open(false)} title={available ? result.message : 'Check GitHub for a newer release'}
        className="relative flex h-8 items-center justify-center gap-1.5 rounded-md border border-accent/30 bg-accent/10 text-accent hover:bg-accent/20">
        <ArrowUpCircle size={14} /> Upgrade
        {available && <span className="absolute -top-1 -right-1 h-2.5 w-2.5 rounded-full bg-good ring-2 ring-panel">
          <span className="sr-only">{result.message}</span>
        </span>}
      </button>
      <button type="button" aria-haspopup="dialog" onClick={() => open(true)}
        className="flex h-8 items-center justify-center gap-1.5 rounded-md border border-line-strong text-fg hover:bg-panel2">
        <Info size={14} /> About
      </button>
    </div>
    <dialog ref={dialog} aria-labelledby={title}
      onClick={e => { if (e.target === dialog.current) close() }}
      className="m-auto w-[min(26rem,calc(100vw-2rem))] rounded-xl border border-line bg-panel p-0 text-fg shadow-xl backdrop:bg-black/60">
      <div className="p-5 text-sm">
        <header className="flex items-start gap-3">
          <span className="rounded-lg bg-accent/10 p-2 text-accent"><Gauge size={22} /></span>
          <div className="flex-1">
            <h2 id={title} className="text-base font-semibold">{about ? 'About Media Optimizer' : 'Upgrade Media Optimizer'}</h2>
            <p className="text-xs text-muted">Running v{version}</p>
          </div>
          <button type="button" aria-label="Close" onClick={close} className="rounded p-1 text-muted hover:bg-panel2 hover:text-fg"><X size={18} /></button>
        </header>
        {about ? <div className="mt-4 space-y-2">
          <p className="text-muted mb-4">Convert movies and TV shows, sync subtitles and review the results on your own computer.</p>
          <ProjectLink href={author}><CircleUserRound size={17} /> Amazing-Earth on GitHub</ProjectLink>
          <ProjectLink href={repository}><BookOpen size={17} /> Media Optimizer repository</ProjectLink>
        </div> : <>
          <div className="my-4">
            <p role="status" className={available ? 'font-medium text-good' : undefined}>
              {progress || result.message}
            </p>
            {status.checked_at && <p className="mt-1 text-xs text-muted">
              Last successful check · {new Date(status.checked_at * 1000).toLocaleString()}
            </p>}
            {problem && <p role="alert" className="mt-2 text-warn">{problem}</p>}
          </div>
          {available && <p className="mb-3 text-muted">Let active conversions finish before running the Windows installer. Reload this page after setup.</p>}
          <ProjectLink href={result.release ?? releases}>
            <BookOpen size={17} /> {result.action ?? 'View GitHub releases'}
          </ProjectLink>
          <div className="mt-4 flex flex-wrap items-center justify-between gap-3 border-t border-line pt-4">
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={updates.daily} disabled={busy} onChange={e => change(e.target.checked)} />
              Check GitHub daily
            </label>
            <Button disabled={busy} onClick={() => change()}>Check now</Button>
          </div>
          <p className="mt-2 text-xs text-muted">Downloads and installation are always manual.</p>
        </>}
      </div>
    </dialog>
  </>
}
