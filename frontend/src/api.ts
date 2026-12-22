export type Media = {
  last_output_size?: number | null
  id: number; library_id: number; kind: string; path: string; rel_path: string; title: string | null
  year: number | null; series: string | null; season: number | null; episode: number | null
  size_bytes: number; est_size_bytes: number | null; container: string | null; duration_s: number | null
  bitrate: number | null; video_codec: string | null; width: number | null; height: number | null
  resolution: string | null; fps: number | null; bit_depth: number | null; hdr: string | null
  audio_codecs: string | null; audio_count: number | null; subtitle_count: number | null
  chapter_count: number | null; status: string; optimized_profile: string | null; nlink: number
  probe_error: string | null; subs_need_transcode: 'picture' | 'styled' | null
  reason: { kind: string; text: string | null } | null
  converted: { at: string | null; with: string | null; sign: string } | null
}
export type MediaCounts = {
  all: number; eligible: number; dolby_vision: number; needs_review: number; skipped: number
  queued: number; review_required: number; completed: number; failed: number
}
export type ProbeAudioTrack = {
  codec: string; profile: string | null; channels: number | null; language: string | null
  default: boolean; title?: string | null; forced?: boolean
}
export type ProbeSubtitleTrack = {
  codec: string; language: string | null; forced: boolean; default: boolean; title?: string | null; hearing_impaired?: boolean; commentary?: boolean
}
export type MediaDetail = Media & {
  probe: {
    container?: string | null; duration_s?: number | null; bitrate?: number | null; size_bytes?: number | null
    video_codec?: string | null; width?: number | null; height?: number | null; fps?: number | null
    bit_depth?: number | null; hdr?: string | null; chapter_count?: number
    audio?: ProbeAudioTrack[]; subtitles?: ProbeSubtitleTrack[]
  } | null
  jobs: { id: number; status: string; profile: string; source_size: number; output_size: number | null; message: string | null; created_at: string; finished_at: string | null }[]
}
export type Subtitle = {
  origin: string | null; release: string | null; output_path: string | null; is_text: number; size_bytes: number | null; embed: number
  id: number; media_id: number; kind: 'sidecar' | 'embedded'; path: string | null; language: string | null
  forced: number; codec: string; status: string; offset_s: number | null; scale: number | null
  cue_count: number | null; message: string | null; preview: { text: string; old_s: number; new_s: number }[]
  media_title: string | null; series: string | null; season: number | null; episode: number | null; media_path: string
  progress?: { part: number | null; eta_s: number | null; step: 'starting' | 'searching' | 'reading' | 'comparing' } | null
}
export type Job = {
  id: number; media_id: number; profile: string; profile_name: string; status: string; priority: number; position: number
  hardware: string; progress: number; fps: number | null; eta_s: number | null; source_size: number
  output_size: number | null; output_path: string | null; engine_version: string | null; message: string | null; attempts: number
  created_at: string; started_at: string | null; finished_at: string | null; path: string
  title: string | null; series: string | null; season: number | null; episode: number | null
  resolution: string | null; video_codec: string | null
  content_verified: boolean; replacement_state?: string | null; checking?: boolean; checks_subtitles: number; asks_first: number
  steps: { name: 'prepare' | 'subtitles' | 'convert' | 'verify' | 'save'; seconds: number; running: boolean }[]
}
export type Library = {
  id: number; name: string; kind: 'movies' | 'tv' | 'other'; root_path: string; temp_path: string | null
  recovery_path: string | null; profile: string; enabled: number; watch: number; min_size_bytes: number
  protection_mode: string; hardware: string; add_synced_subtitles: number
  auto_optimize: number; settle_seconds: number
  subtitle_tracks: 'keep' | 'text' | 'languages'; download_subtitles: number; subtitle_languages: string[]; allow_hearing_impaired: number; ignore_patterns: string[]
  reachable: boolean; disk: { total: number; used: number; free: number } | null
  stats: Stats
}
export type Bucket = { k: string; n: number; s: number }
export type Stats = {
  files: number; bytes: number; eligible_files: number; estimated_recoverable_bytes: number
  by_codec: Bucket[]; by_resolution: Bucket[]; disks?: { path: string; total: number; used: number; free: number }[]
  actual_recovered_bytes?: number; compression_savings_bytes?: number; completed_jobs?: number; failed_jobs?: number
  largest?: Partial<Media>[]
}
export type SubtitleGroup = 'picture' | 'missing' | 'unchecked' | 'synced'
export type SubtitleOverview = {
  language: string; total: number; group: SubtitleGroup; groups: Record<SubtitleGroup, { count: number; ready: number }>
  items: { id: number; title: string | null; year: number | null; series: string | null; season: number | null; episode: number | null
    path: string; kind: string; state: 'ready' | 'busy' | 'waiting' | 'tried' | 'attention'; results?: string[] }[]
  jobs: { attention: number; active: number; waiting: number; done: number }
  bulk: { running: boolean; total: number; done: number; saved: number; stopped: string | null; left_out: string[] } | null
  now: Subtitle | null
}
export type SubtitleSource = { id: string; name: string; enabled: boolean; ready: boolean; automatic: boolean }
export type OpenSubtitles = {
  app_key_set: boolean; username: string | null; password_set: boolean; login_refused: boolean; ready: boolean
  quota: { remaining: number | null; allowed: number | null; reset_at: number } | null
  max_candidates: number; error: string | null
}
export type Server = {
  app: string; name: string; url: string | null; key_set: boolean; version: string | null
  last_ok: number | null; last_error: string | null; mappings: { remote: string; local: string }[]; names: number; webhook_set: boolean
  webhook_last: { event: string; at: number } | null
}
export type SystemStatus = {
  updates: import('./releases').UpdateStatus
  secret_store: { secure: boolean; name: string | null }
  version: string; data_dir: string; service: boolean; can_open_files: boolean; workers_running: boolean; verified_hw_encoders: string[]
  hw_tested_version?: string | null; hw_test_needed?: boolean; cpu_encoders?: Record<string, number>
  paused: boolean; held: string | null; in_schedule: boolean
  ui_hash?: string | null
  counts?: { queue: number; review: number; subtitles: number }
  engines: { handbrake: { path: string | null; version: string | null; encoders: string[]; hardware_encoders: string[] }
    ffprobe: { path: string | null; version: string | null }; ffmpeg: { path: string | null }; dynamic_hdr: { missing: string[] } }
}
export type ArrFolder = { remote: string; local: string | null; library: string | null }
/** Video formats, in the words of someone choosing one. */
export const FORMAT_HELP = {
  hevc: { name: 'H.265', hint: 'Small files. Plays on most TVs, phones and Plex apps from the last several years.' },
  h264: { name: 'H.264', hint: 'Plays on nearly everything, even old TVs, but the files are larger. It cannot keep HDR.' },
  av1: { name: 'AV1', hint: 'The smallest files, but only newer devices can play it.' },
} as const
export type Codec = keyof typeof FORMAT_HELP
export type Profile = { key: string; name: string; description: string; quality?: number; codec?: string }

async function req<T>(method: string, url: string, body?: unknown): Promise<T> {
  const r = await fetch(url, {
    method, headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  })
  if (!r.ok) {
    let msg = r.statusText
    try { const j = await r.json(); msg = typeof j.detail === 'string' ? j.detail : j.detail.map((x: { msg: string }) => x.msg.replace('Value error, ', '')).join('; ') } catch { /* not json */ }
    throw new Error(msg)
  }
  return r.json() as Promise<T>
}
export const api = {
  get: <T,>(url: string) => req<T>('GET', url),
  post: <T,>(url: string, body?: unknown) => req<T>('POST', url, body),
  put: <T,>(url: string, body?: unknown) => req<T>('PUT', url, body),
  patch: <T,>(url: string, body?: unknown) => req<T>('PATCH', url, body),
  del: <T,>(url: string) => req<T>('DELETE', url),
}

export const mediaName = (m: { series: string | null; season: number | null; episode: number | null; title: string | null; path: string }) =>
  m.series && m.season != null && m.episode != null
    ? `${m.series} S${String(m.season).padStart(2, '0')}E${String(m.episode).padStart(2, '0')}`
    : (m.title || m.series || m.path)

export async function syncSubtitles(body: { media_ids?: number[]; series?: string }): Promise<string> {
  const r = await api.post<{ queued: number; skipped: number }>('/api/subtitles/sync', body)
  if (!r.queued && !r.skipped) return 'No text subtitles in your languages were found.'
  return `${r.queued} subtitle${r.queued === 1 ? '' : 's'} queued for sync${r.skipped ? `, ${r.skipped} already done` : ''}.`
}

export function bytes(n: number | null | undefined): string {
  if (n == null) return '–'
  const u = ['B', 'KB', 'MB', 'GB', 'TB', 'PB']
  let i = 0, v = Math.abs(n)
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++ }
  return `${n < 0 ? '-' : ''}${v.toFixed(v >= 100 || i === 0 ? 0 : 1)} ${u[i]}`
}
/** Explain legacy size rejections without changing the recorded job or hiding verification failures. */
export function historyMessage(job: { status: string; message: string | null; source_size: number; output_size: number | null }) {
  const match = job.message?.match(/^rejected: savings above threshold \(([\d.]+)% \(min ([\d.]+)%\)\)$/)
  if (job.status !== 'rejected' || !match || !job.output_size || job.source_size <= job.output_size) return job.message
  return `⚠️ Minimum savings not reached. Your conversion saved ${match[1]}% (${bytes(job.source_size - job.output_size)}), below your configured minimum of ${match[2]}%. Your original file was kept.`
}

export function duration(s: number | null | undefined): string {
  if (!s) return '–'
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60)
  return h ? `${h}h ${m}m` : `${m}m ${Math.round(s % 60)}s`
}
export const savings = (m: { size_bytes: number; est_size_bytes: number | null }) =>
  m.est_size_bytes == null ? null : m.size_bytes - m.est_size_bytes

export const CODEC_NAMES: Record<string, string> = {
  h264: 'H.264', hevc: 'H.265', av1: 'AV1', mpeg2video: 'MPEG-2', vc1: 'VC-1', mpeg4: 'MPEG-4', vp9: 'VP9',
}

export const formatCodec = (codec?: string | null): string =>
  codec ? (CODEC_NAMES[codec.toLowerCase()] ?? codec.toUpperCase()) : '–'

export const formatResolution = (res?: string | null): string =>
  !res ? '–' : res === '2160p' ? '4K' : res

const AUDIO_NAMES: Record<string, string> = {
  truehd: 'TrueHD', dts: 'DTS', eac3: 'EAC3', ac3: 'AC3', aac: 'AAC', flac: 'FLAC', opus: 'Opus', mp3: 'MP3',
}

const prettyAudio = (codec: string): string => {
  const c = codec.trim().toLowerCase()
  if (c.startsWith('pcm_')) return 'PCM'
  return AUDIO_NAMES[c] ?? c.toUpperCase()
}

export function formatAudioSummary(raw?: string | null): { short: string; full: string; count: number } {
  const list = (raw ?? '').split(',').map(s => s.trim()).filter(Boolean)
  if (!list.length) return { short: '–', full: '–', count: 0 }
  const counts = new Map<string, number>()
  for (const item of list) {
    const label = prettyAudio(item)
    counts.set(label, (counts.get(label) ?? 0) + 1)
  }
  const parts = [...counts.entries()].map(([label, n]) => (n > 1 ? `${n}× ${label}` : label))
  const full = parts.join(', ')
  const short = parts.length <= 2 ? full : `${parts.slice(0, 2).join(', ')} +${parts.length - 2} more`
  return { short, full, count: list.length }
}

export const plural = (n: number, singular: string, pluralForm = `${singular}s`): string =>
  `${n} ${n === 1 ? singular : pluralForm}`
