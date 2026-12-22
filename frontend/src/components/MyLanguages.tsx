import { X } from 'lucide-react'
import { useState } from 'react'
import { api } from '../api'
import { ErrorNote } from './ui'
import { useLanguages, useMyLanguages } from './hooks'

/** A list of languages with at least one in it. The first one is the main one. */
export function LanguagePicker({ value, onChange, disabled }: { value: string[]; onChange: (v: string[]) => void; disabled?: boolean }) {
  const languages = useLanguages()
  const name = (c: string) => languages?.find(x => x.code === c)?.name ?? c
  return <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="My subtitle languages">
    {value.map(c => <span key={c} className="inline-flex items-center gap-1 pl-2.5 pr-1 h-8 rounded-md border border-accent/60 bg-accent/10">{name(c)}
      {value.length > 1 && <button type="button" disabled={disabled} title={`Remove ${name(c)}`} aria-label={`Remove ${name(c)}`} className="p-1 rounded hover:bg-panel2"
        onClick={() => onChange(value.filter(x => x !== c))}><X size={12} /></button>}{value.length === 1 && <span className="w-1.5" />}</span>)}
    <select className="inp" aria-label="Add a language" value="" disabled={disabled || !languages} onChange={e => onChange([...value, e.target.value])}>
      <option value="">Add a language…</option>
      {languages?.filter(x => !value.includes(x.code)).map(x => <option key={x.code} value={x.code}>{x.name}</option>)}</select>
  </div>
}

/** The same, saved as soon as it changes. */
export default function MyLanguages() {
  const { data, refresh } = useMyLanguages()
  const [err, setErr] = useState<string | null>(null)
  const save = (value: string[]) => api.put('/api/settings/subtitle_languages', { value })
    .then(() => setErr(null)).catch(e => setErr(String(e.message))).finally(refresh)
  return <><ErrorNote error={err} /><LanguagePicker value={data?.subtitle_languages ?? []} disabled={!data} onChange={save} /></>
}
