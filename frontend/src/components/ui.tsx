import type { ReactNode } from 'react'

export function Page({ title, actions, children }: { title: string; actions?: ReactNode; children: ReactNode }) {
  return (
    <div className="flex flex-col h-full">
      <header className="flex items-center justify-between gap-4 px-6 h-14 border-b border-line bg-panel shrink-0">
        <h1 className="text-lg font-semibold">{title}</h1>
        <div className="flex items-center gap-2">{actions}</div>
      </header>
      <div className="flex-1 overflow-auto p-6">{children}</div>
    </div>
  )
}

export function Card({ title, children, className = '' }: { title?: string; children: ReactNode; className?: string }) {
  return (
    <section className={`rounded-lg border border-line bg-panel p-4 ${className}`}>
      {title && <h2 className="text-xs uppercase tracking-wide text-muted mb-3">{title}</h2>}
      {children}
    </section>
  )
}

export function Stat({ label, value, hint, tone }: { label: string; value: ReactNode; hint?: ReactNode; tone?: 'good' | 'warn' | 'bad' }) {
  const color = tone === 'good' ? 'text-good' : tone === 'warn' ? 'text-warn' : tone === 'bad' ? 'text-bad' : ''
  return (
    <Card>
      <div className="text-xs uppercase tracking-wide text-muted">{label}</div>
      <div className={`text-2xl font-semibold mt-1 ${color}`}>{value}</div>
      {hint && <div className="text-xs text-muted mt-1">{hint}</div>}
    </Card>
  )
}

export function Button({ children, onClick, kind = 'default', disabled, title, type = 'button' }: {
  children: ReactNode; onClick?: () => void; kind?: 'default' | 'primary' | 'danger' | 'highlight' | 'soft'; disabled?: boolean
  title?: string; type?: 'button' | 'submit'
}) {
  const k = kind === 'primary' ? 'bg-accent text-white border-accent hover:opacity-90'
    : kind === 'highlight' ? 'bg-warn text-black border-warn font-medium hover:opacity-90'
    : kind === 'soft' ? 'border-accent/60 bg-accent/10 text-accent font-medium hover:bg-accent/20'
    : kind === 'danger' ? 'border-bad text-bad hover:bg-bad/10' : 'border-line hover:bg-panel2'
  return (
    <button type={type} title={title} disabled={disabled} onClick={onClick}
      className={`inline-flex items-center gap-1.5 px-3 h-8 rounded-md border text-sm disabled:opacity-40 ${k}`}>
      {children}
    </button>
  )
}

const STATUS_TONE: Record<string, string> = {
  eligible: 'bg-accent/15 text-accent', queued: 'bg-accent/15 text-accent', converting: 'bg-accent/25 text-accent',
  preparing: 'bg-accent/25 text-accent', verifying: 'bg-accent/25 text-accent', replacing: 'bg-warn/20 text-warn',
  review_required: 'bg-warn/20 text-warn', needs_review: 'bg-warn/20 text-warn', completed: 'bg-good/15 text-good', converted: 'bg-good/15 text-good',
  failed: 'bg-bad/15 text-bad', rejected: 'bg-panel2 text-muted', skipped: 'bg-panel2 text-muted',
  not_found: 'bg-panel2 text-muted', synced: 'bg-good/15 text-good', in_sync: 'bg-good/15 text-good', syncing: 'bg-accent/25 text-accent',
  applying: 'bg-warn/20 text-warn', reported: 'bg-accent/15 text-accent',
  dolby_vision: 'bg-warn/20 text-warn', profile: 'bg-warn/20 text-warn', unreadable: 'bg-bad/15 text-bad',
  cancelled: 'bg-panel2 text-muted', discovered: 'bg-panel2 text-muted',
}
export function Badge({ status, label }: { status: string; label?: string }) {
  return <span className={`inline-block px-2 py-0.5 rounded text-xs whitespace-nowrap ${STATUS_TONE[status] ?? 'bg-panel2'}`}>
    {label ?? status.replace('_', ' ')}</span>
}

export function Bar({ value, max, tone = 'accent' }: { value: number; max: number; tone?: 'accent' | 'good' | 'warn' }) {
  const pct = max ? Math.min(100, (100 * value) / max) : 0
  const c = tone === 'good' ? 'bg-good' : tone === 'warn' ? 'bg-warn' : 'bg-accent'
  return <div className="h-2 rounded bg-panel2 overflow-hidden"><div className={`h-full ${c}`} style={{ width: `${pct}%` }} /></div>
}

/** Busy, but there is nothing to count. Stands still for people who turned animations off. */
export const Busy = () => <div role="progressbar" aria-label="Working" className="h-2 rounded bg-panel2 overflow-hidden"><div className="busy h-full w-1/4 rounded bg-accent" /></div>

export function Empty({ children }: { children: ReactNode }) {
  return <div className="text-muted text-sm py-10 text-center">{children}</div>
}

export function ErrorNote({ error }: { error: string | null }) {
  return error ? <div className="mb-4 rounded border border-bad/40 bg-bad/10 text-bad text-sm px-3 py-2">{error}</div> : null
}
