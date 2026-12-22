export type Draft = {
  name: string; description: string; codec: 'hevc' | 'av1' | 'h264'; encoder: string
  quality: number; hw_quality: number; encoder_preset: string; bit_depth: 8 | 10; max_height: number | null; max_width: number | null
  crop_mode: string; hdr: 'keep' | 'skip'; audio: 'keep' | 'convert_lossless'; audio_encoder: string; audio_bitrate: number
  audio_languages: string[]; subtitle_languages: string[]; keep_chapters: boolean; container: string
  min_savings_pct: number | null; decoding: 'auto' | 'gpu' | 'cpu'
}

export type DecodeSpeeds = Record<string, { cpu_fps: number; gpu_fps: number }>

export const FORMATS = { hevc: 'H.265', av1: 'AV1', h264: 'H.264' }
/** Usual value, lowest and highest on the slider, and how many steps make a clear difference. */
export const SCALE = {
  hevc: { cpu: [22, 14, 34], gpu: [26, 16, 38], step: 3 },
  h264: { cpu: [20, 14, 32], gpu: [23, 14, 36], step: 3 },
  av1: { cpu: [28, 16, 50], gpu: [30, 18, 50], step: 5 },
} as const

export const NEW_PROFILE: Draft = {
  name: '', description: '', codec: 'hevc', encoder: 'auto', quality: 22, hw_quality: 26, encoder_preset: 'medium',
  bit_depth: 10, max_height: null, max_width: null, crop_mode: 'conservative', hdr: 'keep', audio: 'keep', audio_encoder: 'eac3',
  audio_bitrate: 640, audio_languages: [], subtitle_languages: [], keep_chapters: true, container: 'av_mkv',
  min_savings_pct: null, decoding: 'auto',
}

/** The editable part of any profile, built-in ones included. */
export function toDraft(p: Record<string, unknown>): Draft {
  const known = Object.fromEntries(Object.keys(NEW_PROFILE).filter(k => p[k] !== undefined).map(k => [k, p[k]]))
  return { ...NEW_PROFILE, ...known }
}

export const SPEEDS = [['slowest', 'Slowest'], ['slower', 'Slower'], ['slow', 'Slow'], ['medium', 'Medium'], ['fast', 'Fast'], ['faster', 'Faster'], ['veryfast', 'Fastest']] as const

/** Graphics encoders that passed the test here and make this format. */
export const cardsFor = (d: Pick<Draft, 'codec' | 'bit_depth'>, verified: string[]) =>
  verified.filter(e => e.includes(d.codec === 'hevc' ? 'h265' : d.codec) && (d.bit_depth === 10) === e.endsWith('10bit'))

export function qualityHint(value: number, usual: number, step: number) {
  const n = (usual - value) / step
  return n >= 1.3 ? 'Very close to the original. Large files.' : n >= 0.5 ? 'High quality. Larger files.'
    : n > -0.5 ? 'Balanced. A good place to start.' : n > -1.3 ? 'Smaller files. Some detail is lost.'
      : 'Smallest files. Loss is easy to see.'
}
