import { X } from 'lucide-react'
import { type FormEvent, type ReactNode, useEffect, useState } from 'react'
import { api, bytes, type SystemStatus } from '../api'
import { Button, Card, ErrorNote } from './ui'
import { type Draft, type DecodeSpeeds, FORMATS, SCALE, SPEEDS, cardsFor, qualityHint } from './profileSettings'
import { usePoll } from './hooks'

type Preview = {
  command: string; encoder: string; uses: 'cpu' | 'gpu'; decodes_on: 'cpu' | 'gpu'; warnings: string[]
  example: { from: number; to: number }
}
const SIZES = [['2160', '4K (2160p)', 3840], ['1440', '1440p', 2560], ['1080', '1080p', 1920], ['720', '720p', 1280], ['576', '576p', 1024], ['480', '480p', 854]] as const

/** The largest picture size. Nothing is ever made larger. */
export function PictureSize({ d, set, original }: { d: Draft; set: (c: Partial<Draft>) => void; original?: { width: number; height: number } | null }) {
  const [free, setFree] = useState(d.max_width !== null && d.max_height === null)
  const value = free ? 'width' : d.max_height ?? ''
  const pick = (v: string) => {
    setFree(v === 'width')
    const size = SIZES.find(s => s[0] === v)
    set(v === 'width' ? { max_height: null, max_width: Math.min(1920, original?.width ?? 1920) } : { max_height: size ? Number(v) : null, max_width: size ? size[2] : null })
  }
  return <div className="flex flex-col gap-1 min-w-0">
    <label className="flex flex-col gap-1"><span>Largest picture size</span>
      <select className="inp" value={value} onChange={e => pick(e.target.value)}>
        <option value="">Same as the original{original ? ` (${original.width} × ${original.height})` : ''}</option>
        {SIZES.map(([h, label, w]) => <option key={h} value={h} disabled={!!original && original.width <= w && original.height <= Number(h)}>{label}</option>)}
        <option value="width">Choose the width</option></select></label>
    {free && <label className="flex items-center gap-2 text-xs text-muted">Width
      <input type="number" className="inp w-24" min={320} max={7680} step={2} value={d.max_width || ''} onChange={e => set({ max_width: Number(e.target.value) })} /> pixels. The height follows.</label>}
    <span className="text-xs text-muted">Smaller videos keep their size.</span></div>
}

export default function ProfileEditor({ initial, editKey, notes, onDone, onCancel }: {
  initial: Draft; editKey?: string; notes?: string[]; onDone: () => void; onCancel: () => void
}) {
  const [d, setD] = useState(initial)
  const [err, setErr] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [preview, setPreview] = useState<Preview | null>(null)
  const [problem, setProblem] = useState<string | null>(null)
  const { data: sys } = usePoll(() => api.get<SystemStatus>('/api/system/status'), 0)
  const { data: settings } = usePoll(() => api.get<{ hw_decoding?: DecodeSpeeds }>('/api/settings'), 0)
  const { data: languages } = usePoll(() => api.get<{ code: string; name: string }[]>('/api/subtitle-languages'), 0)
  const set = (change: Partial<Draft>) => setD(v => ({ ...v, ...change }))

  useEffect(() => {
    let current = true
    const t = setTimeout(() => {
      api.post<Preview>('/api/profiles/preview', { ...d, name: d.name.trim() || 'New profile' })
        .then(p => { if (current) { setPreview(p); setProblem(null) } })
        .catch(e => { if (current) setProblem(String(e.message)) })
    }, 300)
    return () => { current = false; clearTimeout(t) }
  }, [d])

  const setCodec = (codec: Draft['codec']) => set({
    codec, encoder: 'auto', quality: SCALE[codec].cpu[0], hw_quality: SCALE[codec].gpu[0],
    ...(codec === 'h264' ? { bit_depth: 8 as const, hdr: 'skip' as const } : d.codec === 'h264' ? { bit_depth: 10 as const, hdr: 'keep' as const } : {}),
  })
  const save = (e: FormEvent) => {
    e.preventDefault()
    setSaving(true)
    const request = editKey ? api.put(`/api/profiles/${editKey}`, d) : api.post('/api/profiles', d)
    request.then(onDone).catch(x => { setErr(String(x.message)); setSaving(false) })
  }
  const cards = cardsFor(d, sys?.verified_hw_encoders ?? [])
  const encoders = [...new Set([...cards, ...(['auto', 'cpu'].includes(d.encoder) ? [] : [d.encoder])])]
  const speed = Object.values(settings?.hw_decoding ?? {})[0]

  const slider = (key: 'quality' | 'hw_quality', where: 'cpu' | 'gpu', label: string) => {
    const [usual, min, max] = SCALE[d.codec][where]
    const id = `p-${key}`
    return <div>
      <label htmlFor={id} className="flex justify-between"><span>{label}</span><b>{d[key]}</b></label>
      <input id={id} type="range" className="w-full accent-[var(--accent)]" min={Math.min(min, d[key])} max={Math.max(max, d[key])} step={1}
        value={d[key]} onChange={e => set({ [key]: Number(e.target.value) })} aria-describedby={`${id}-hint`} />
      <div id={`${id}-hint`} className="text-xs text-muted">{qualityHint(d[key], usual, SCALE[d.codec].step)}</div>
    </div>
  }
  const languagePicker = (key: 'audio_languages' | 'subtitle_languages', label: string) => (
    <div><label className="flex flex-col gap-1"><span>{label}</span>
      <select className="inp" value="" onChange={e => e.target.value && set({ [key]: [...d[key], e.target.value] })}>
        <option value="">{d[key].length ? 'Add another language' : 'All languages'}</option>
        {languages?.filter(l => !d[key].includes(l.code)).map(l => <option key={l.code} value={l.code}>{l.name}</option>)}</select></label>
      {d[key].length > 0 && <ul className="flex flex-wrap gap-1.5 mt-2">{d[key].map(c => {
        const name = languages?.find(l => l.code === c)?.name ?? c
        return <li key={c} className="inline-flex items-center gap-1 rounded bg-panel2 pl-2 pr-1 h-7 text-xs">{name}
          <button type="button" className="p-1 rounded hover:text-bad" aria-label={`Remove ${name}`} onClick={() => set({ [key]: d[key].filter(x => x !== c) })}><X size={12} /></button></li>
      })}</ul>}</div>)

  return (
    <form onSubmit={save} className="grid grid-cols-1 xl:grid-cols-[minmax(0,1fr)_22rem] gap-4 items-start text-sm">
      <div className="space-y-4 min-w-0">
        {!!notes?.length && <Card title="What will be different">
          <ul className="list-disc pl-5 space-y-1">{notes.map(n => <li key={n}>{n}</li>)}</ul></Card>}
        <Card title="Name"><Grid>
          <Field label="Name"><input className="inp" required maxLength={60} value={d.name} onChange={e => set({ name: e.target.value })} /></Field>
          <Field label="Description (optional)"><input className="inp" maxLength={300} value={d.description} onChange={e => set({ description: e.target.value })} /></Field>
        </Grid></Card>

        <Card title="Encoding: making the new file"><Grid>
          <Field label="Format" hint={{ hevc: 'Small files that most recent devices play.', av1: 'Smallest files, but older TVs cannot play it.', h264: 'Plays everywhere. Larger files, no HDR.' }[d.codec]}>
            <select className="inp" value={d.codec} onChange={e => setCodec(e.target.value as Draft['codec'])}>
              {Object.entries(FORMATS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></Field>
          <Field label="Encode on" hint="The graphics card is much faster. The processor is slow, but gives the best quality for the file size.">
            <select className="inp" value={d.encoder} onChange={e => set({ encoder: e.target.value })}>
              <option value="auto">Automatic (graphics card if it works)</option><option value="cpu">Processor</option>
              {encoders.map(e => <option key={e} value={e}>Graphics card: {e}{cards.includes(e) ? '' : ' (not tested here)'}</option>)}</select></Field>
          {slider('quality', 'cpu', 'Quality on the processor (RF)')}
          {slider('hw_quality', 'gpu', 'Quality on the graphics card (CQ)')}
          <p className="md:col-span-2 text-xs text-muted -mt-1">Lower numbers mean better quality. The two scales are different, so equal numbers do not look equal.</p>
          <Field label="Speed" hint="Slower makes a better picture for the same size.">
            <select className="inp" value={d.encoder_preset} onChange={e => set({ encoder_preset: e.target.value })}>
              {SPEEDS.map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></Field>
          <Field label="Colour depth" hint={d.codec === 'h264' ? 'Most players cannot play 10-bit H.264.' : '10-bit has smoother skies and shadows, and HDR needs it.'}>
            <select className="inp" value={d.bit_depth} disabled={d.codec === 'h264'}
              onChange={e => set(e.target.value === '10' ? { bit_depth: 10, hdr: 'keep', encoder: d.encoder === 'cpu' ? 'cpu' : 'auto' } : { bit_depth: 8, hdr: 'skip', encoder: d.encoder === 'cpu' ? 'cpu' : 'auto' })}>
              <option value={10}>10-bit</option><option value={8}>8-bit</option></select></Field>
          <Field label="HDR videos">
            <select className="inp" value={d.hdr} disabled={d.bit_depth === 8} onChange={e => set({ hdr: e.target.value as Draft['hdr'] })}>
              <option value="keep">Convert and keep HDR</option><option value="skip">Leave alone</option></select></Field>
          <PictureSize d={d} set={set} />
          <Field label="Black bars">
            <select className="inp" value={d.crop_mode} onChange={e => set({ crop_mode: e.target.value })}>
              <option value="conservative">Crop carefully</option><option value="auto">Crop automatically</option><option value="none">Keep</option></select></Field>
          <Field label="File type">
            <select className="inp" value={d.container} onChange={e => set({ container: e.target.value })}>
              <option value="av_mkv">MKV (holds everything)</option><option value="av_mp4">MP4</option></select></Field>
        </Grid></Card>

        <Card title="Decoding: reading the original">
          <fieldset className="space-y-2"><legend className="sr-only">Decode on</legend>
            {([['auto', 'Automatic', 'Uses the graphics card when it was clearly faster in the test on this computer.'],
              ['gpu', 'Graphics card', 'Tries the graphics card first. If that fails, the processor is used.'],
              ['cpu', 'Processor', 'Works with every video.']] as const).map(([k, label, hint]) =>
              <label key={k} className="flex items-start gap-2"><input type="radio" name="decoding" className="mt-1" checked={d.decoding === k} onChange={() => set({ decoding: k })} />
                <span>{label}<span className="block text-xs text-muted">{hint}</span></span></label>)}
          </fieldset>
          <p className="mt-3 text-xs text-muted">{speed ? `Measured here in 4K, encoding on the graphics card: ${speed.cpu_fps.toFixed(0)} frames per second with the processor decoding, ${speed.gpu_fps.toFixed(0)} with the graphics card.`
            : 'Not measured on this computer yet. Run “Test graphics encoders” on the Settings page.'}</p>
        </Card>

        <Card title="Sound, subtitles and chapters"><Grid>
          <Field label="Sound" hint="TrueHD, DTS-HD and other lossless tracks take the most space.">
            <select className="inp" value={d.audio} onChange={e => set({ audio: e.target.value as Draft['audio'] })}>
              <option value="keep">Copy every track unchanged</option><option value="convert_lossless">Shrink lossless tracks</option></select></Field>
          {d.audio === 'convert_lossless' ? <div className="grid grid-cols-2 gap-3">
            <Field label="Convert to"><select className="inp" value={d.audio_encoder} onChange={e => set({ audio_encoder: e.target.value })}>
              <option value="eac3">E-AC3</option><option value="av_aac">AAC</option></select></Field>
            <Field label="Surround bitrate"><select className="inp" value={d.audio_bitrate} onChange={e => set({ audio_bitrate: Number(e.target.value) })}>
              {[640, 448, 384, 256].map(b => <option key={b} value={b}>{b} kbit/s</option>)}</select></Field></div> : <div />}
          {languagePicker('audio_languages', 'Audio languages to keep')}
          {languagePicker('subtitle_languages', 'Subtitle languages to keep')}
          <label className="flex items-center gap-2"><input type="checkbox" checked={d.keep_chapters} onChange={e => set({ keep_chapters: e.target.checked })} /> Keep chapters</label>
        </Grid></Card>
      </div>

      <div className="space-y-4 xl:sticky xl:top-0 min-w-0">
        <div className="flex gap-2"><Button type="submit" kind="primary" disabled={saving || !!problem}>{editKey ? 'Save changes' : 'Save profile'}</Button>
          <Button onClick={onCancel}>Cancel</Button></div>
        <div role="alert"><ErrorNote error={err} /></div>
        <div role="status">{problem && <div className="rounded border border-bad/40 bg-bad/10 text-bad px-3 py-2">{problem}</div>}</div>
        {preview && !problem && <Card title="On this computer">
          <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1">
            <dt className="text-muted">Encodes on</dt><dd>{preview.uses === 'gpu' ? 'Graphics card' : 'Processor'} <span className="text-muted">({preview.encoder})</span></dd>
            <dt className="text-muted">Decodes on</dt><dd>{preview.decodes_on === 'gpu' ? 'Graphics card' : 'Processor'}</dd>
            <dt className="text-muted">Estimate</dt><dd>{bytes(preview.example.from)} → about {bytes(preview.example.to)}</dd>
          </dl>
          <p className="text-xs text-muted mt-2">Rough estimate for a two-hour 1080p Blu-ray film. Real films vary a lot.</p>
          {preview.warnings.length > 0 && <ul className="mt-3 pt-3 border-t border-line list-disc pl-5 space-y-1 text-warn">{preview.warnings.map(w => <li key={w}>{w}</li>)}</ul>}
        </Card>}
        {preview && !problem && <Card title="HandBrake command">
          <code className="block text-xs break-words select-all">{preview.command}</code>
          <p className="text-xs text-muted mt-2">Example with three audio tracks and two subtitles. Track numbers depend on the video.</p>
        </Card>}
      </div>
    </form>
  )
}

export const Grid = ({ children }: { children: ReactNode }) => <div className="grid grid-cols-1 md:grid-cols-2 gap-4">{children}</div>
export const Field = ({ label, hint, children }: { label: string; hint?: string; children: ReactNode }) => (
  <label className="flex flex-col gap-1 min-w-0"><span>{label}</span>{children}{hint && <span className="text-xs text-muted">{hint}</span>}</label>)
