import { api, type SystemStatus } from '../api'
import { Card } from './ui'
import { usePoll } from './hooks'

/** Shown until every conversion program is found. */
export default function EngineSetup() {
  const { data: s } = usePoll(() => api.get<SystemStatus>('/api/system/status'), 10000)
  if (!s) return null
  const e = s.engines
  const missing = [
    { name: 'HandBrakeCLI', ok: !!e.handbrake.path, id: 'HandBrake.HandBrake.CLI' },
    { name: 'FFmpeg', ok: !!e.ffmpeg.path && !!e.ffprobe.path, id: 'Gyan.FFmpeg' },
  ].filter(x => !x.ok)
  if (!missing.length) return null
  return (
    <Card title="Finish setting up" className="mb-4 text-sm">
      <p>{missing.map(m => m.name).join(' and ')} {missing.length > 1 ? 'were' : 'was'} not found, so nothing can be converted yet. To install, open a terminal{s.service ? ' as administrator' : ''} and run:</p>
      {missing.map(m => <code key={m.id} className="block mt-2 p-2 rounded bg-panel2 select-all break-all">winget install --id {m.id} --exact{s.service ? ' --scope machine' : ''}</code>)}
      <p className="mt-2 text-xs text-muted">Then restart {s.service ? 'the Media Optimizer service, or the computer' : 'the app from a new terminal'}.</p>
    </Card>
  )
}
