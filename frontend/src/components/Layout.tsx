import {
  Activity, ArrowUpCircle, Captions, CheckCircle2, Cog, ExternalLink, Film, FolderTree, Gauge, History, LayoutDashboard,
  Layers, ListOrdered, Moon, RefreshCw, ScrollText, Server, Settings, SlidersHorizontal, Sun, Tv,
} from 'lucide-react'
import { type ReactNode, useEffect, useState } from 'react'
import { NavLink, Outlet } from 'react-router-dom'
import { api, type SystemStatus } from '../api'
import { releaseStatus } from '../releases'
import AppInfo from './AppInfo'
import { Button } from './ui'
import UpdateBenchmarkModal from './UpdateBenchmarkModal'
import Welcome from './Welcome'
import { usePoll } from './hooks'

type Item = { to: string; label: string; icon: ReactNode; badgeKey?: 'queue' | 'review' | 'subtitles'; tone?: 'accent' | 'warn' }
const NAV: { group: string; items: Item[] }[] = [
  { group: '', items: [{ to: '/', label: 'Dashboard', icon: <LayoutDashboard size={16} /> }] },
  { group: 'Media', items: [
    { to: '/movies', label: 'Movies', icon: <Film size={16} /> },
    { to: '/tv', label: 'TV Shows', icon: <Tv size={16} /> },
    { to: '/libraries', label: 'Libraries', icon: <FolderTree size={16} /> },
  ] },
  { group: 'Activity', items: [
    { to: '/batch', label: 'Batch Convert', icon: <Layers size={16} /> },
    { to: '/queue', label: 'Conversion Queue', icon: <ListOrdered size={16} />, badgeKey: 'queue', tone: 'accent' },
    { to: '/review', label: 'Review Required', icon: <CheckCircle2 size={16} />, badgeKey: 'review', tone: 'warn' },
    { to: '/subtitles', label: 'Subtitles', icon: <Captions size={16} />, badgeKey: 'subtitles', tone: 'warn' },
    { to: '/history', label: 'History', icon: <History size={16} /> },
  ] },
  { group: 'Optimization', items: [
    { to: '/profiles', label: 'Quality Profiles', icon: <SlidersHorizontal size={16} /> },
  ] },
  { group: 'System', items: [
    { to: '/settings', label: 'Settings', icon: <Settings size={16} /> },
    { to: '/system', label: 'Status', icon: <Server size={16} /> },
    { to: '/events', label: 'Events', icon: <ScrollText size={16} /> },
  ] },
]

function loadedUiHash(): string | null {
  const s = document.querySelector<HTMLScriptElement>('script[src*="/assets/index-"]')
  const match = s?.getAttribute('src')?.match(/\/assets\/(index-[^/]+\.js)/)
  return match ? match[1] : null
}

export default function Layout() {
  const [light, setLight] = useState(() => localStorage.getItem('theme') === 'light')
  const [clientHash] = useState<string | null>(loadedUiHash)
  const { data: sys, refresh } = usePoll(() => api.get<SystemStatus>('/api/system/status'), 5000)

  useEffect(() => {
    document.documentElement.classList.toggle('light', light)
    localStorage.setItem('theme', light ? 'light' : 'dark')
  }, [light])

  const counts = sys?.counts
  const update = sys?.updates && releaseStatus(sys.version, sys.updates)
  const staleUi = !!(clientHash && sys?.ui_hash && clientHash !== sys.ui_hash)
  const port = typeof window !== 'undefined' && window.location.port ? `:${window.location.port}` : ''

  return (
    <div className="flex h-full">
      <aside className="w-56 shrink-0 bg-panel border-r border-line flex flex-col max-md:hidden">
        <div className="h-14 flex items-center gap-2 px-4 border-b border-line">
          <Gauge className="text-accent" size={20} />
          <span className="font-semibold">Media Optimizer</span>
        </div>
        <nav className="flex-1 overflow-auto py-2" aria-label="Main">
          {NAV.map(g => (
            <div key={g.group} className="mb-2">
              {g.group && <div className="px-4 pt-3 pb-1 text-[11px] uppercase tracking-wider text-muted">{g.group}</div>}
              {g.items.map(i => {
                const count = i.badgeKey && counts ? counts[i.badgeKey] : 0
                const pillTone = i.tone === 'warn' ? 'bg-warn/20 text-warn' : 'bg-accent/20 text-accent'
                return (
                  <NavLink key={i.to} to={i.to} end={i.to === '/'}
                    className={({ isActive }) => `flex items-center gap-2.5 px-4 py-1.5 text-sm border-l-2 ${
                      isActive ? 'border-accent bg-panel2 text-fg' : 'border-transparent text-muted hover:text-fg hover:bg-panel2'}`}>
                    {i.icon}
                    <span className="flex-1 truncate">{i.label}</span>
                    {count > 0 && (
                      <span className={`px-1.5 py-0.5 rounded-full text-[11px] font-medium tabular-nums leading-none ${pillTone}`}>
                        {count}
                      </span>
                    )}
                  </NavLink>
                )
              })}
            </div>
          ))}
        </nav>
        <div className="border-t border-line px-4 py-2.5 space-y-2">
          {sys && <>
            <AppInfo version={sys.version} updates={sys.updates} refresh={refresh} />
            <div className="text-[11px] text-muted leading-tight">
              <div>{sys.service ? 'Background service' : 'Your account'}{port ? ` · ${port}` : ''}</div>
              <div className="opacity-75">v{sys.version}</div>
            </div>
          </>}
          <button onClick={() => setLight(!light)} className="flex items-center gap-2 text-xs text-muted hover:text-fg">
            {light ? <Moon size={14} /> : <Sun size={14} />} {light ? 'Dark theme' : 'Light theme'}
          </button>
        </div>
      </aside>
      <nav className="md:hidden fixed bottom-0 inset-x-0 z-10 bg-panel border-t border-line flex justify-around py-2" aria-label="Mobile">
        {([
          ['/', LayoutDashboard, 0, ''],
          ['/movies', Film, 0, ''],
          ['/tv', Tv, 0, ''],
          ['/queue', Activity, counts?.queue ?? 0, 'bg-accent'],
          ['/review', CheckCircle2, counts?.review ?? 0, 'bg-warn'],
          ['/system', Cog, 0, ''],
        ] as const).map(([to, Icon, count, dot]) => (
          <NavLink key={to} to={to} className="relative p-2 text-muted">
            <Icon size={18} />
            {count > 0 && <span className={`absolute top-1.5 right-1.5 h-2 w-2 rounded-full ${dot}`} />}
          </NavLink>
        ))}
      </nav>
      <main className="flex-1 min-w-0 max-md:pb-14 flex flex-col">
        {!staleUi && update?.release && (
          <div role="status" className="flex flex-wrap items-center gap-x-4 gap-y-1 px-4 md:px-6 py-2 bg-good/10 border-b border-good/30 text-sm shrink-0">
            <span className="flex items-center gap-2 font-medium"><ArrowUpCircle size={16} className="text-good" />{update.message}</span>
            <a className="inline-flex items-center gap-1 font-medium text-accent underline underline-offset-2"
              href={update.release} target="_blank" rel="noopener noreferrer">
              {update.action}<ExternalLink size={14} />
            </a>
          </div>
        )}
        {staleUi && (
          <div role="status" className="flex flex-wrap items-center justify-between gap-2 px-6 py-2 bg-accent/15 border-b border-accent/40 text-sm shrink-0">
            <span>Media Optimizer was updated. Reload to use the new interface.</span>
            <Button kind="primary" onClick={() => window.location.reload()}><RefreshCw size={14} /> Reload</Button>
          </div>
        )}
        <div className="flex-1 min-h-0">
          <Outlet />
        </div>
      </main>
      <Welcome />
      <UpdateBenchmarkModal sys={sys} staleUi={staleUi} onDone={refresh} />
    </div>
  )
}
