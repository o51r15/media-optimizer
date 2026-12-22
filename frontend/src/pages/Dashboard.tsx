import { Link } from 'react-router-dom'
import { api, bytes, formatCodec, formatResolution, type Job, plural, type Stats } from '../api'
import EngineSetup from '../components/EngineSetup'
import JobSteps from '../components/JobSteps'
import LiveStats from '../components/LiveStats'
import MovedNotice from '../components/MovedNotice'
import { Bar, Button, Card, Empty, ErrorNote, Page, Stat } from '../components/ui'
import { usePoll } from '../components/hooks'
import { openSetup } from '../components/setupEvent'

export default function Dashboard() {
  const { data: s, error } = usePoll(() => api.get<Stats>('/api/stats'), 5000)
  const { data: active } = usePoll(() => api.get<Job[]>('/api/queue?status=preparing,converting,verifying,replacing'), 2000)
  const disk = s?.disks?.reduce((a, d) => ({ total: a.total + d.total, used: a.used + d.used, free: a.free + d.free }),
    { total: 0, used: 0, free: 0 })
  return (
    <Page title="Dashboard">
      <ErrorNote error={error} />
      <EngineSetup />
      <MovedNotice />
      {s && !s.files && !s.disks?.length && <Card title="Get started" className="mb-4 text-sm">
        <p className="mb-3">Choose the folders with your movies and shows to see how much space you can save.</p>
        <Button kind="primary" onClick={openSetup}>Choose folders</Button></Card>}
      <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-4 mb-4">
        <Stat label="Storage used" value={disk ? bytes(disk.used) : '–'}
          hint={disk && disk.total ? `${((100 * disk.used) / disk.total).toFixed(1)}% of ${bytes(disk.total)}` : 'add a library'} />
        <Stat label="Free space" value={disk ? bytes(disk.free) : '–'} tone={disk && disk.total && disk.free / disk.total < 0.15 ? 'warn' : undefined} />
        <Stat label="Estimated recoverable" value={bytes(s?.estimated_recoverable_bytes)}
          hint={<>
            <span>estimate across {plural(s?.eligible_files ?? 0, 'video')} ready to convert</span>
            {(s?.eligible_files ?? 0) > 0 && (
              <Link className="block mt-1 text-accent hover:underline" to="/batch">Open Batch Convert →</Link>
            )}
          </>} />
        <Stat label="Space freed by replacements" value={bytes(s?.actual_recovered_bytes)} tone="good"
          hint={`${bytes(s?.compression_savings_bytes)} smaller across ${plural(s?.completed_jobs ?? 0, 'replacement')} · ${s?.failed_jobs ?? 0} failed`} />
      </div>
      <LiveStats className="mb-4" />
      <div className="grid grid-cols-1 xl:grid-cols-3 gap-4">
        <Card title="Converting now" className="xl:col-span-3">
          {!active?.length ? (
            <Empty>
              Nothing converting. <Link className="text-accent hover:underline" to="/batch">Review Batch Convert</Link> or{' '}
              <Link className="text-accent hover:underline" to="/movies">browse Movies</Link>.
            </Empty>
          ) : (
            active.map(j => (
              <div key={j.id} className="mb-3">
                <div className="flex justify-between text-sm mb-1">
                  <span className="truncate">{j.series && j.season != null && j.episode != null ? `${j.series} S${j.season}E${j.episode}` : j.title}</span>
                </div>
                <JobSteps job={j} />
              </div>
            ))
          )}
        </Card>
        <Card title="Storage by codec"><Breakdown rows={s?.by_codec} total={s?.bytes} formatKey={formatCodec} /></Card>
        <Card title="Storage by resolution">
          <Breakdown rows={s?.by_resolution} total={s?.bytes} formatKey={k => k === '2160p' ? '4K (2160p)' : formatResolution(k)} />
        </Card>
        <Card title="Largest files">
          {!s?.largest?.length ? <Empty>No media scanned yet.</Empty> : (
            <ol className="text-sm space-y-1.5">
              {s.largest.map(m => (
                <li key={m.id} className="flex justify-between gap-2">
                  <span className="truncate">{m.series && m.season != null && m.episode != null ? `${m.series} S${m.season}E${m.episode}` : m.title}</span>
                  <span className="text-muted shrink-0">{bytes(m.size_bytes)}</span>
                </li>))}
            </ol>)}
        </Card>
      </div>
    </Page>
  )
}

function Breakdown({ rows, total, formatKey }: { rows?: { k: string; n: number; s: number }[]; total?: number; formatKey?: (k: string) => string }) {
  if (!rows?.length) return <Empty>No data yet.</Empty>
  return (
    <div className="space-y-2.5">
      {rows.map(r => (
        <div key={r.k}>
          <div className="flex justify-between text-sm mb-1">
            <span>{formatKey ? formatKey(r.k) : r.k}</span>
            <span className="text-muted">{bytes(r.s)} · {plural(r.n, 'file')}</span>
          </div>
          <Bar value={r.s} max={total || 1} />
        </div>))}
    </div>
  )
}
