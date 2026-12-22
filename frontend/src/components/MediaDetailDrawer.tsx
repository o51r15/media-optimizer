import { Captions, Check, Copy, ListPlus, Search, X } from 'lucide-react'
import { useEffect, useState } from 'react'
import {
  api, bytes, duration, historyMessage, formatCodec, formatResolution, type Media,
  type MediaDetail, mediaName, savings, type Subtitle,
} from '../api'
import FindSubtitles from './FindSubtitles'
import { convertedText } from './QueueVideos'
import { MediaStatus } from './Status'
import { Badge, Button, ErrorNote } from './ui'
import { MEANING, SUB_STATUS_LABEL } from './statusLabels'

const TEXT_SUBS = new Set(['subrip', 'srt', 'mov_text', 'webvtt', 'text'])
const STYLED_SUBS = new Set(['ass', 'ssa'])

function subtitleKind(codec: string): { label: string; tone: string } {
  const c = codec.toLowerCase()
  if (TEXT_SUBS.has(c)) return { label: 'Text', tone: 'bg-good/15 text-good' }
  if (STYLED_SUBS.has(c)) return { label: 'Styled', tone: 'bg-warn/20 text-warn' }
  return { label: 'Picture', tone: 'bg-warn/20 text-warn' }
}

function channelsLabel(ch: number | null): string {
  if (!ch) return ''
  if (ch === 8) return '7.1'
  if (ch === 6) return '5.1'
  if (ch === 2) return '2.0'
  if (ch === 1) return '1.0'
  return `${ch}ch`
}

export default function MediaDetailDrawer({
  media,
  busy,
  onClose,
  onConvert,
  onSyncSubtitles,
}: {
  media: Media
  busy?: boolean
  onClose: () => void
  onConvert: (m: Media) => void
  onSyncSubtitles: (m: Media) => void
}) {
  const [detail, setDetail] = useState<MediaDetail | null>(null)
  const [subs, setSubs] = useState<Subtitle[]>([])
  const [loadedId, setLoadedId] = useState<number | null>(null)
  const [error, setError] = useState<{ id: number; msg: string } | null>(null)
  const [copied, setCopied] = useState(false)
  const [finding, setFinding] = useState(false)

  useEffect(() => {
    let stale = false
    Promise.all([
      api.get<MediaDetail>(`/api/media/${media.id}`),
      api.get<Subtitle[]>(`/api/media/${media.id}/subtitles`),
    ]).then(([d, s]) => {
      if (stale) return
      setDetail(d)
      setSubs(s)
      setError(null)
      setLoadedId(media.id)
    }).catch(e => {
      if (stale) return
      setError({ id: media.id, msg: String((e as Error).message) })
      setLoadedId(media.id)
    })
    return () => { stale = true }
  }, [media.id, finding])

  const loading = loadedId !== media.id
  const activeError = error && error.id === media.id ? error.msg : null
  const activeDetail = detail && detail.id === media.id ? detail : null
  const activeSubs = loadedId === media.id ? subs : []

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape' && !document.querySelector('dialog[open]')) onClose() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  const kind = media.converted && ['skipped', 'completed', 'discovered'].includes(media.status)
    ? 'converted' : media.status === 'completed' ? 'tested' : media.reason?.kind ?? media.status
  const meaning = MEANING[kind] ?? { label: kind.replace('_', ' '), help: '' }
  const extra = kind === 'converted' && media.converted
    ? `Found because ${media.converted.sign === 'record' ? 'it was ' : ''}${convertedText(media.converted)}.`
    : media.reason?.text ?? ''
  const estSave = savings(media)
  const audioTracks = activeDetail?.probe?.audio ?? []
  const embeddedSubs = activeDetail?.probe?.subtitles ?? []
  const sidecarSubs = activeSubs.filter(s => s.kind === 'sidecar')
  const titleText = media.series
    ? `${mediaName(media)}${media.title ? ` · ${media.title}` : ''}`
    : `${media.title ?? media.path}${media.year ? ` (${media.year})` : ''}`

  const copyPath = () => {
    navigator.clipboard.writeText(media.path).then(() => {
      setCopied(true)
      setTimeout(() => setCopied(false), 2000)
    }).catch(() => {})
  }

  return (
    <div
      className="fixed inset-0 z-40 flex justify-end bg-black/50"
      onClick={e => { if (e.target === e.currentTarget) onClose() }}
    >
      <aside
        role="dialog"
        aria-modal="true"
        aria-labelledby="drawer-title"
        className="w-full max-w-xl h-full bg-panel border-l border-line flex flex-col shadow-2xl"
      >
        <header className="flex items-start justify-between gap-3 px-5 py-4 border-b border-line shrink-0">
          <div className="min-w-0">
            <h2 id="drawer-title" className="text-base font-semibold break-words">{titleText}</h2>
            <div className="mt-1.5"><MediaStatus m={media} /></div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close details"
            className="p-1.5 rounded-md text-muted hover:text-fg hover:bg-panel2 shrink-0"
          >
            <X size={18} />
          </button>
        </header>

        <div className="flex-1 overflow-auto p-5 space-y-5 text-sm">
          <div className="flex flex-wrap gap-2">
            <Button kind="primary" disabled={busy} onClick={() => onConvert(media)}>
              <ListPlus size={14} /> Convert…
            </Button>
            <Button onClick={() => onSyncSubtitles(media)}>
              <Captions size={14} /> Sync subtitles
            </Button>
            <Button title="Look for text subtitles online and save the one that matches the speech" onClick={() => setFinding(true)}>
              <Search size={14} /> Find subtitles
            </Button>
          </div>

          <section className="rounded-lg border border-line bg-bg p-3.5 space-y-1.5">
            <div className="text-xs uppercase tracking-wide text-muted">Status details</div>
            <p className="text-fg">{meaning.help || meaning.label}</p>
            {extra && <p className="text-xs text-muted">{extra}</p>}
            {media.probe_error && <p className="text-xs text-bad break-words">{media.probe_error}</p>}
            {media.nlink > 1 && (
              <p className="text-xs text-warn">
                This file has {media.nlink} hard links (for example, still seeding). Converting it frees no disk space until the other links are removed.
              </p>
            )}
          </section>

          <ErrorNote error={activeError} />

          <section className="space-y-2">
            <div className="text-xs uppercase tracking-wide text-muted">File &amp; Video</div>
            <div className="rounded-lg border border-line bg-bg p-3 space-y-3">
              <div className="flex items-start gap-2">
                <span className="flex-1 min-w-0 text-xs text-muted [overflow-wrap:anywhere]">{media.path}</span>
                <Button onClick={copyPath}>
                  {copied ? <><Check size={13} /> Copied</> : <><Copy size={13} /> Copy</>}
                </Button>
              </div>
              <dl className="grid grid-cols-2 sm:grid-cols-3 gap-x-4 gap-y-2 text-xs">
                <div><dt className="text-muted">Size</dt><dd className="font-medium mt-0.5">{bytes(media.size_bytes)}</dd></div>
                <div><dt className="text-muted">{media.last_output_size != null ? 'Last output' : 'Est. converted'}</dt><dd className="font-medium mt-0.5">{bytes(media.est_size_bytes)}</dd></div>
                <div><dt className="text-muted">{media.last_output_size != null ? 'Last savings' : 'Est. savings'}</dt><dd className={`font-medium mt-0.5 ${estSave && estSave > 0 ? 'text-good' : ''}`}>{estSave && estSave > 0 ? bytes(estSave) : '–'}</dd></div>
                <div><dt className="text-muted">Duration</dt><dd className="font-medium mt-0.5">{duration(media.duration_s)}</dd></div>
                <div><dt className="text-muted">Bitrate</dt><dd className="font-medium mt-0.5">{media.bitrate ? `${(media.bitrate / 1e6).toFixed(1)} Mb/s` : '–'}</dd></div>
                <div><dt className="text-muted">Video</dt><dd className="font-medium mt-0.5">{formatResolution(media.resolution)} {formatCodec(media.video_codec)}{media.hdr ? ` · ${media.hdr}` : ''}</dd></div>
                <div><dt className="text-muted">Frame rate</dt><dd className="font-medium mt-0.5">{media.fps ? `${media.fps} fps` : '–'}</dd></div>
                <div><dt className="text-muted">Bit depth</dt><dd className="font-medium mt-0.5">{media.bit_depth ? `${media.bit_depth}-bit` : '–'}</dd></div>
                <div><dt className="text-muted">Container / Chapters</dt><dd className="font-medium mt-0.5">{media.container ?? '–'}{media.chapter_count != null ? ` · ${media.chapter_count} ch` : ''}</dd></div>
              </dl>
            </div>
          </section>

          {loading ? (
            <p className="text-xs text-muted">Loading tracks and history…</p>
          ) : (
            <>
              <section className="space-y-2">
                <div className="text-xs uppercase tracking-wide text-muted">Audio tracks ({audioTracks.length || media.audio_count || 0})</div>
                {audioTracks.length ? (
                  <ul className="rounded-lg border border-line bg-bg divide-y divide-line text-xs">
                    {audioTracks.map((t, i) => (
                      <li key={i} className="px-3 py-2 flex items-center justify-between gap-2">
                        <div className="min-w-0">
                          <span className="font-medium">{t.codec.toUpperCase()}</span>
                          {t.channels ? <span className="text-muted"> · {channelsLabel(t.channels)}</span> : null}
                          {t.language ? <span className="text-muted"> · {t.language}</span> : null}
                          {t.title ? <span className="text-muted truncate"> — {t.title}</span> : null}
                        </div>
                        <div className="flex gap-1 shrink-0">
                          {t.default && <span className="px-1.5 py-0.5 rounded bg-panel2 text-muted">default</span>}
                          {t.forced && <span className="px-1.5 py-0.5 rounded bg-panel2 text-muted">forced</span>}
                        </div>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="text-xs text-muted">{media.audio_codecs || 'No audio track details recorded.'}</p>
                )}
              </section>

              <section className="space-y-2">
                <div className="text-xs uppercase tracking-wide text-muted">
                  Subtitles ({embeddedSubs.length + sidecarSubs.length})
                </div>
                {embeddedSubs.length || sidecarSubs.length ? (
                  <ul className="rounded-lg border border-line bg-bg divide-y divide-line text-xs">
                    {embeddedSubs.map((t, i) => {
                      const k = subtitleKind(t.codec)
                      return (
                        <li key={`emb-${i}`} className="px-3 py-2 flex items-center justify-between gap-2">
                          <div className="min-w-0">
                            <span className="font-medium">{t.language ?? 'unknown'}</span>
                            <span className="text-muted"> · {t.codec}</span>
                            {t.title ? <span className="text-muted"> — {t.title}</span> : null}
                          </div>
                          <div className="flex items-center gap-1 shrink-0">
                            {t.default && <span className="px-1.5 py-0.5 rounded bg-panel2 text-muted">default</span>}
                            {t.forced && <span className="px-1.5 py-0.5 rounded bg-panel2 text-muted">forced</span>}
                            <span className={`px-1.5 py-0.5 rounded ${k.tone}`}>{k.label}</span>
                          </div>
                        </li>
                      )
                    })}
                    {sidecarSubs.map(s => (
                      <li key={`side-${s.id}`} className="px-3 py-2 flex items-center justify-between gap-2">
                        <div className="min-w-0 truncate">
                          <span className="font-medium">{s.language ?? 'unknown'}</span>
                          <span className="text-muted"> · External ({s.path?.split(/[\\/]/).pop() ?? s.codec})</span>
                        </div>
                        <Badge status={s.status} label={SUB_STATUS_LABEL[s.status] ?? s.status.replace('_', ' ')} />
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="text-xs text-muted">No subtitle tracks found.</p>
                )}
              </section>

              {!!activeDetail?.jobs?.length && (
                <section className="space-y-2">
                  <div className="text-xs uppercase tracking-wide text-muted">Conversion history ({activeDetail.jobs.length})</div>
                  <ul className="rounded-lg border border-line bg-bg divide-y divide-line text-xs">
                    {activeDetail.jobs.map(j => (
                      <li key={j.id} className="px-3 py-2 space-y-1">
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-medium">#{j.id} · {j.profile}</span>
                          <Badge status={j.status} label={MEANING[j.message?.startsWith('dry run') ? 'tested' : j.status]?.label ?? j.status.replace('_', ' ')} />
                        </div>
                        {j.message && <p className="text-muted break-words whitespace-pre-line">{historyMessage(j)}</p>}
                      </li>
                    ))}
                  </ul>
                </section>
              )}
            </>
          )}
        </div>
      </aside>
      {finding && <FindSubtitles mediaId={media.id} onClose={() => setFinding(false)} />}
    </div>
  )
}
