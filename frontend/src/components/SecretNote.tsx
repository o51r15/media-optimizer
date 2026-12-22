import { Lock } from 'lucide-react'
import { api, type SystemStatus } from '../api'
import { usePoll } from './hooks'

/** Says where a password or key is kept. Shown only when the app knows that the place is secure. */
export default function SecretNote({ className = '' }: { className?: string }) {
  const { data } = usePoll(() => api.get<SystemStatus>('/api/system/status'), 0)
  if (!data?.secret_store.secure) return null
  const name = data.secret_store.name
  return <p className={`flex items-start gap-1.5 text-xs text-muted ${className}`}><Lock size={12} className="mt-0.5 shrink-0" aria-hidden />
    <span>Stored in {name === 'Windows Credential Manager' ? "Windows' secure password storage (Credential Manager)" : `the system's secure password storage (${name})`}, not in a plain text file.
      {data.service && ' It belongs to the account of the background service, so enter it again if you change how the app runs.'}</span></p>
}
