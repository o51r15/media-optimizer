import { useEffect, useState } from 'react'
import { api, type MediaDetail, type SystemStatus } from '../api'
import { Field, PictureSize } from './ProfileEditor'
import { Button } from './ui'
import { cardsFor, type Draft, FORMATS, qualityHint, SCALE, SPEEDS } from './profileSettings'
import { usePoll } from './hooks'

const BRAND: Record<string, string> = { nvenc: 'NVIDIA', qsv: 'Intel', vce: 'AMD' }
const maker = (e: string) => e.split('_')[0]
/** What each encoder calls its speeds. */
const speedName = (encoder: string, codec: string, key: string, label: string) => {
  const i = SPEEDS.findIndex(s => s[0] === key)
  if (maker(encoder) === 'nvenc') return `${label} (p${7 - i})`
  if (encoder === 'cpu' && codec === 'av1') return `${label} (preset ${[2, 3, 4, 6, 8, 9, 10][i]})`
  return encoder === 'cpu' ? `${label} (${key === 'slowest' ? 'veryslow' : key})` : label
}

/** The settings of one conversion, chosen on the Convert screen. */
export default function CustomSettings({ d, set, total, hdr, uhdHdr, movie }: {
  d: Draft; set: (c: Partial<Draft>) => void; total: number; hdr: number; uhdHdr: number; movie: MediaDetail | null
}) {
  const { data: sys } = usePoll(() => api.get<SystemStatus>('/api/system/status'), 0)
  const [name, setName] = useState('')
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null)
  const [saving, setSaving] = useState(false)
  const verified = sys?.verified_hw_encoders ?? []
  const cards = cardsFor(d, verified)
  const gpu = d.encoder !== 'cpu'
  const scale = { nvenc: 'CQ', qsv: 'ICQ', vce: 'QP' }[maker(d.encoder)] ?? 'RF'
  const key = gpu ? 'hw_quality' as const : 'quality' as const
  const [usual, low, high] = SCALE[d.codec][gpu ? 'gpu' : 'cpu']
  const most = d.codec === 'av1' ? 63 : 51
  const onlyHdr = total > 0 && hdr === total

  /** Changing the format or the colour depth needs another encoder: stay on the same card if it can. */
  const change = (c: Partial<Draft>) => {
    const next = { ...d, ...c }
    const same = cardsFor(next, verified)
    set({ ...c, hdr: next.bit_depth === 10 ? 'keep' : 'skip', encoder: gpu ? same.find(e => maker(e) === maker(d.encoder)) ?? same[0] ?? 'cpu' : 'cpu' })
  }
  const setCodec = (codec: Draft['codec']) => codec !== d.codec && change({
    codec, quality: SCALE[codec].cpu[0], hw_quality: SCALE[codec].gpu[0], bit_depth: codec === 'h264' ? 8 : d.codec === 'h264' ? 10 : d.bit_depth })
  // HDR needs 10-bit colour, so it cannot be switched off.
  useEffect(() => { if (hdr && d.codec !== 'h264' && d.bit_depth === 8) change({ bit_depth: 10 }) })  // eslint-disable-line react-hooks/exhaustive-deps

  const save = () => {
    setSaving(true)
    api.post('/api/profiles', { ...d, name }).then(() => { setNote({ ok: true, text: `Saved “${name.trim()}”. You find it in the Quality list next time.` }); setName('') })
      .catch(e => setNote({ ok: false, text: String(e.message) })).finally(() => setSaving(false))
  }
  // Intel and AMD cards have three speeds.
  const speeds = gpu && maker(d.encoder) !== 'nvenc' ? [['slow', 'Best quality'], ['medium', 'Balanced'], ['fast', 'Fastest']] as const : SPEEDS
  const speed = speeds.some(s => s[0] === d.encoder_preset) ? d.encoder_preset : ['slowest', 'slower'].includes(d.encoder_preset) ? 'slow' : 'fast'
  const shrinks = (d.max_height ?? 9999) < 2160 || (d.max_width ?? 9999) < 3840

  return <section aria-label="Custom settings" className="rounded-lg border border-accent/60 bg-accent/5 p-4 space-y-4">
    <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
      <Field label="Format" hint={{ hevc: 'Small files that most recent devices play.', av1: 'Smallest files, but older TVs cannot play it.', h264: 'Plays nearly everywhere. Larger files, no HDR.' }[d.codec]}>
        <select className="inp" value={d.codec} onChange={e => setCodec(e.target.value as Draft['codec'])}>
          {(['hevc', 'h264', 'av1'] as const).map(c => <option key={c} value={c} disabled={c === 'h264' && onlyHdr}>{FORMATS[c]}{c === 'h264' && onlyHdr ? ' (cannot keep HDR)' : ''}</option>)}</select></Field>
      <Field label="Encode on" hint={cards.length ? 'The graphics card is much faster. The processor is slow, but gives the best quality for the file size.' : 'No graphics card has passed the test for this format. You can run it on the Settings page.'}>
        <select className="inp" value={d.encoder} onChange={e => set({ encoder: e.target.value })}>
          <option value="cpu">Processor</option>
          {cards.map(e => <option key={e} value={e}>Graphics card{BRAND[maker(e)] ? ` (${BRAND[maker(e)]})` : ''}</option>)}</select></Field>
      <div className="md:col-span-2">
        <div className="flex items-center justify-between gap-3"><label htmlFor="c-quality">Quality ({scale})</label>
          <input type="number" aria-label={`Quality, ${scale}`} className="inp w-20" min={1} max={most} step={1} value={d[key] || ''} onChange={e => set({ [key]: Math.min(most, Number(e.target.value)) })} /></div>
        <input id="c-quality" type="range" className="w-full mt-1 accent-[var(--accent)]" min={Math.min(low, d[key] || low)} max={Math.max(high, d[key])} step={1} value={d[key] || usual}
          onChange={e => set({ [key]: Number(e.target.value) })} aria-describedby="c-quality-hint" />
        <div id="c-quality-hint" className="text-xs text-muted">{qualityHint(d[key], usual, SCALE[d.codec].step)} A lower number means better quality and a bigger file. Most people use {usual - 4} to {usual + 4}. The processor and the graphics card count differently, so the same number does not look the same on both.</div>
      </div>
      <Field label="Speed" hint="Slower takes longer, and makes a better picture for the same file size.">
        <select className="inp" value={speed} onChange={e => set({ encoder_preset: e.target.value })}>
          {speeds.map(([k, label]) => <option key={k} value={k}>{speedName(d.encoder, d.codec, k, label)}</option>)}</select></Field>
      <PictureSize d={d} set={set} original={movie?.width && movie.height ? { width: movie.width, height: movie.height } : null} />
      <label className="flex items-start gap-2"><input type="checkbox" className="mt-1" checked={d.bit_depth === 10} disabled={d.codec === 'h264' || hdr > 0} onChange={e => change({ bit_depth: e.target.checked ? 10 : 8 })} />
        <span>10-bit colour<span className="block text-xs text-muted">{d.codec === 'h264' ? 'Most players cannot play 10-bit H.264.' : hdr ? 'Always on here, because HDR needs it.' : 'Smoother skies and shadows. Most recent devices can play it.'}</span></span></label>
      <Field label="Sound" hint={d.audio === 'keep' ? 'Nothing is lost.' : 'Only lossless tracks, such as TrueHD and DTS-HD, are converted, to 5.1 at most. Other tracks are copied.'}>
        <select className="inp" value={d.audio === 'keep' ? 'keep' : d.audio_encoder} onChange={e => set(e.target.value === 'keep' ? { audio: 'keep' } : { audio: 'convert_lossless', audio_encoder: e.target.value })}>
          <option value="keep">Copy every track unchanged</option><option value="eac3">Shrink lossless tracks to E-AC3</option><option value="av_aac">Shrink lossless tracks to AAC</option></select></Field>
    </div>
    {uhdHdr > 0 && shrinks && <p role="alert" className="text-warn">{total === 1 ? 'This is a 4K HDR video.' : 'Some of these are 4K HDR videos.'} A smaller picture loses detail that cannot be brought back. HDR itself is kept.</p>}
    <div className="border-t border-line pt-3">
      <div className="flex flex-wrap items-end gap-2">
        <label className="flex flex-col gap-1 flex-1 min-w-48"><span className="text-xs text-muted">Use these settings again later (optional)</span>
          <input className="inp" maxLength={60} placeholder="Name" value={name} onChange={e => { setName(e.target.value); setNote(null) }} /></label>
        <Button disabled={saving || !name.trim()} onClick={save}>Save as a quality profile</Button></div>
      {note && <p role="status" className={`mt-1.5 ${note.ok ? 'text-good' : 'text-bad'}`}>{note.text}</p>}
    </div>
  </section>
}
