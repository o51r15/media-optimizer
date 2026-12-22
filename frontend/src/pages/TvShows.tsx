import { Captions, ChevronDown, ChevronRight, FolderPlus, ListPlus } from 'lucide-react'
import { Fragment, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, bytes, duration, type Library, syncSubtitles } from '../api'
import MediaTable from '../components/MediaTable'
import { useQueueVideos } from '../components/QueueVideos'
import { Button, Empty, ErrorNote, Page } from '../components/ui'
import { usePoll } from '../components/hooks'

type Series = { series: string; seasons: number; episodes: number; size_bytes: number; est_savings_bytes: number }

const EP_COLS = [
  {
    key: 'ep', label: 'Episode', sort: 'episode',
    render: (m: { season: number | null; episode: number | null; title: string | null; duration_s: number | null; bitrate: number | null }) => (
      <div className="min-w-0">
        <div className="font-medium">S{String(m.season ?? 0).padStart(2, '0')}E{String(m.episode ?? 0).padStart(2, '0')} <span className="text-muted font-normal">{m.title}</span></div>
        <div className="text-xs text-muted">{duration(m.duration_s)}{m.bitrate ? ` · ${(m.bitrate / 1e6).toFixed(1)} Mb/s` : ''}</div>
      </div>
    ),
  },
]

export default function TvShows() {
  const { data, error, refresh } = usePoll(() => api.get<Series[]>('/api/tv/series'), 10000)
  const { data: libs } = usePoll(() => api.get<Library[]>('/api/libraries'), 10000)
  const go = useNavigate()
  const [open, setOpen] = useState<string | null>(null)
  const { start, msg, setMsg, notice } = useQueueVideos(refresh)
  const syncSeries = (series: string) => syncSubtitles({ series }).then(m => setMsg(`${series}: ${m}`)).catch(e => setMsg(String(e.message)))
  return (
    <Page title="TV Shows" actions={msg && <span className="text-sm text-muted">{msg}</span>}>
      <ErrorNote error={error} />
      {notice}
      {!data?.length ? <Empty>{!data || !libs ? 'Loading…' : libs.some(l => l.kind === 'tv') ? 'No episodes found yet. The Libraries page shows whether the scan is still running.' : <>
        <p className="mb-4">No TV library scanned yet.</p>
        <Button kind="primary" onClick={() => go('/libraries', { state: { add: 'tv' } })}><FolderPlus size={14} /> Add TV shows</Button></>}</Empty> : (
        <div className="rounded-lg border border-line overflow-hidden">
          <table className="w-full text-sm">
            <thead className="bg-panel text-muted text-xs uppercase"><tr>
              <th className="text-left px-3 py-2">Series</th><th className="text-right px-3">Seasons</th>
              <th className="text-right px-3">Episodes</th><th className="text-right px-3">Total size</th>
              <th className="text-right px-3">Est. savings</th><th className="px-3" /></tr></thead>
            <tbody>
              {data.map(s => (<Fragment key={s.series}>
                <tr className="border-t border-line hover:bg-panel2 cursor-pointer" onClick={() => setOpen(open === s.series ? null : s.series)}>
                  <td className="px-3 py-2 font-medium">{open === s.series ? <ChevronDown size={14} className="inline" /> : <ChevronRight size={14} className="inline" />} {s.series}</td>
                  <td className="text-right px-3">{s.seasons}</td><td className="text-right px-3">{s.episodes}</td>
                  <td className="text-right px-3">{bytes(s.size_bytes)}</td>
                  <td className="text-right px-3 text-good">{s.est_savings_bytes > 0 ? bytes(s.est_savings_bytes) : '–'}</td>
                  <td className="px-3 py-1 text-right whitespace-nowrap space-x-1.5" onClick={e => e.stopPropagation()}>
                    <Button onClick={() => syncSeries(s.series)} title="Match subtitle timing to the speech in every episode"><Captions size={14} /> Sync subtitles</Button>
                    <Button onClick={() => start({ series: s.series, only_eligible: false })} title="Convert every episode that is worth it"><ListPlus size={14} /> Convert…</Button></td>
                </tr>
                {open === s.series && <tr><td colSpan={6} className="bg-bg p-3">
                  <MediaTable params={{ kind: 'tv', series: s.series }} firstColumn={EP_COLS[0]} /></td></tr>}
              </Fragment>))}
            </tbody>
          </table>
        </div>)}
    </Page>
  )
}
