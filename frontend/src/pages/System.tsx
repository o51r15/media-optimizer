import { CheckCircle2, XCircle } from 'lucide-react'
import { api, type SystemStatus } from '../api'
import AppInfo from '../components/AppInfo'
import EngineSetup from '../components/EngineSetup'
import { Card, ErrorNote, Page } from '../components/ui'
import { usePoll } from '../components/hooks'

const Row = ({ ok, label, detail }: { ok: boolean; label: string; detail?: string | null }) => (
    <div className="flex items-start gap-2 py-1.5 text-sm">{ok ? <CheckCircle2 size={16} className="text-good mt-0.5" /> : <XCircle size={16} className="text-bad mt-0.5" />}
      <div><div>{label}</div><div className="text-xs text-muted break-all">{detail ?? 'not found'}</div></div></div>)

export default function System() {
  const { data: s, error, refresh } = usePoll(() => api.get<SystemStatus>('/api/system/status'), 10000)
  return (
    <Page title="System Status">
      <ErrorNote error={error} />
      <EngineSetup />
      {s && <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
        <Card title="Conversion engines (independent programs)">
          <Row ok={!!s.engines.handbrake.path} label={`HandBrakeCLI ${s.engines.handbrake.version ?? ''}`} detail={s.engines.handbrake.path} />
          <Row ok={!!s.engines.ffprobe.path} label={`FFprobe ${s.engines.ffprobe.version ?? ''}`} detail={s.engines.ffprobe.path} />
          <Row ok={!!s.engines.ffmpeg.path} label="FFmpeg" detail={s.engines.ffmpeg.path} />
          <Row ok={!s.engines.dynamic_hdr.missing.length} label="Tools that keep Dolby Vision and HDR10+" detail={s.engines.dynamic_hdr.missing.length ? `Not found: ${s.engines.dynamic_hdr.missing.join(', ')}. Only needed when a graphics card converts such videos.${s.engines.dynamic_hdr.missing.includes('mkvmerge') ? ' For mkvmerge, run: winget install --id MoritzBunkus.MKVToolNix --exact' : ''}` : 'dovi_tool, hdr10plus_tool, mkvmerge'} />
        </Card>
        <Card title="Hardware encoders">
          <div className="text-sm">Listed by HandBrake: {s.engines.handbrake.hardware_encoders.join(', ') || 'none'}</div>
          <div className="text-sm mt-1">Verified by a test encode: {s.verified_hw_encoders.join(', ') || 'none yet'}</div>
          <div className="text-xs text-muted mt-2">"Automatic" only uses a GPU encoder after it has passed a real test encode on this machine.</div>
        </Card>
        <Card title="Application">
          <div className="mb-2 md:hidden"><AppInfo version={s.version} updates={s.updates} refresh={refresh} /></div>
          <div className="text-sm">Version {s.version}</div>
          <div className="text-sm">Data folder <span className="text-muted break-all">{s.data_dir}</span></div>
          <div className="text-sm">Workers {!s.workers_running ? 'paused' : s.held ? `waiting: ${s.held}` : s.in_schedule ? 'running' : 'waiting for the processing hours'}</div>
        </Card>
      </div>}
    </Page>
  )
}
