import { Captions, CircleHelp } from 'lucide-react'
import { type ReactNode, useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import type { Media } from '../api'
import { convertedText } from './QueueVideos'
import { Badge } from './ui'
import { MEANING } from './statusLabels'

const SUBS = {
  picture: { label: 'Picture subtitles', help: 'This video has subtitles, but they are stored as pictures instead of text. They work, but with some players Plex has to re-encode the video while they are on, which is hard on the server. When you convert it, leave Check subtitles ticked to look for a text version.' },
  styled: { label: 'Styled subtitles', help: 'This video has subtitles, but only in a styled format. They work, but with some players Plex has to re-encode the video while they are on, which is hard on the server. This does not affect converting.' },
}
const LEGEND = ['eligible', 'dolby_vision', 'small_gain', 'converted', 'review_required', 'rejected', 'profile', 'unreadable', 'failed']

/** Explains its content on hover, focus, or tap. Drawn over the page, because the tables cut off what sticks out. */
export function Hint({ text, children }: { text: string; children: ReactNode }) {
  const [at, setAt] = useState<DOMRect | null>(null)
  const triggerRef = useRef<HTMLSpanElement>(null)
  const clean = text.trim()

  useEffect(() => {
    if (!at) return
    const close = () => setAt(null)
    const onPointerDown = (e: PointerEvent) => {
      if (triggerRef.current && !triggerRef.current.contains(e.target as Node)) close()
    }
    window.addEventListener('scroll', close, true)
    window.addEventListener('resize', close)
    window.addEventListener('pointerdown', onPointerDown)
    return () => {
      window.removeEventListener('scroll', close, true)
      window.removeEventListener('resize', close)
      window.removeEventListener('pointerdown', onPointerDown)
    }
  }, [at])

  if (!clean) return <>{children}</>
  const show = (e: { currentTarget: HTMLElement }) => setAt(e.currentTarget.getBoundingClientRect())
  const below = at && at.top < 160
  const maxWidth = Math.min(288, typeof window !== 'undefined' ? window.innerWidth - 16 : 288)
  return <span ref={triggerRef} tabIndex={0} className="relative inline-block cursor-help focus-visible:rounded"
    onMouseEnter={show} onMouseLeave={() => setAt(null)} onFocus={show} onBlur={() => setAt(null)}
    onKeyDown={e => { if (e.key === 'Escape') setAt(null) }}
    onClick={e => { e.stopPropagation(); setAt(cur => cur ? null : e.currentTarget.getBoundingClientRect()) }}>
    {children}<span className="sr-only">. {clean}</span>
    {at && createPortal(<span role="tooltip" className="fixed z-50 w-72 max-w-[min(18rem,calc(100vw-16px))] rounded-lg border border-line bg-panel2 px-3 py-2 text-xs text-fg shadow-lg pointer-events-none"
      style={{ left: Math.max(8, Math.min(at.left, window.innerWidth - maxWidth - 8)), ...(below ? { top: at.bottom + 6 } : { bottom: window.innerHeight - at.top + 6 }) }}>{clean}</span>, document.body)}
  </span>
}

const subsBadge = (s: { label: string }) => <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-xs bg-panel2 text-muted whitespace-nowrap"><Captions size={12} /> {s.label}</span>

export function MediaStatus({ m }: { m: Media }) {
  const kind = m.converted && ['skipped', 'completed', 'discovered'].includes(m.status) ? 'converted' : m.status === 'completed' ? 'tested' : m.reason?.kind ?? m.status
  const it = MEANING[kind] ?? { label: kind.replace('_', ' '), help: '' }
  const more = kind === 'converted' && m.converted ? ` Found because ${m.converted.sign === 'record' ? 'it was ' : ''}${convertedText(m.converted)}.` : m.reason?.text ? ` ${m.reason.text}` : ''
  return <span className="flex flex-wrap items-center gap-1">
    <Hint text={it.help + more}><Badge status={kind} label={it.label} /></Hint>
    {m.subs_need_transcode ? <Hint text={SUBS[m.subs_need_transcode].help}>{subsBadge(SUBS[m.subs_need_transcode])}</Hint> : null}
    {m.nlink > 1 ? <Hint text="This file is in use in two places (a hard link), for example because it is still being seeded. Converting it frees no space until the other one is gone."><span className="text-xs text-muted">🔗</span></Hint> : null}
  </span>
}

export function StatusHelp() {
  return <details className="mb-3 text-sm">
    <summary className="inline-flex items-center gap-1.5 cursor-pointer text-muted hover:text-fg"><CircleHelp size={14} /> What do the labels mean?</summary>
    <dl className="mt-2 rounded-lg border border-line bg-panel p-3 grid gap-x-4 gap-y-2 sm:grid-cols-[max-content_1fr]">
      {LEGEND.map(k => <div key={k} className="contents"><dt><Badge status={k} label={MEANING[k].label} /></dt><dd className="text-muted">{MEANING[k].help}</dd></div>)}
      <div className="contents"><dt>{subsBadge(SUBS.picture)}</dt><dd className="text-muted">{SUBS.picture.help}</dd></div>
    </dl>
  </details>
}
