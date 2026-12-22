import { api, type SystemStatus } from '../api'
import { Card } from './ui'
import { usePoll } from './hooks'

/** How the app runs, and how to change it. Changing needs Windows' permission, so it is done from the icon. */
export default function RunCard() {
  const { data } = usePoll(() => api.get<SystemStatus>('/api/system/status'), 0)
  if (!data) return null
  return <Card title="How the app runs" className="max-w-2xl text-sm mb-6">
    {data.service ? <>
      <p><b>As a background service.</b> It also runs when nobody is signed in. It has its own Windows account, so it can open folders on another computer only after you give it a sign-in. The steps are in docs/INSTALL.md.</p>
      <p className="mt-2 text-muted">To run it only while you are signed in, and open network drives without a password: open Media Optimizer from the Start menu, right-click its icon next to the clock and choose <b>Run only when I sign in</b>.</p>
    </> : <>
      <p><b>While you are signed in.</b> It runs as you, so it can open the same drives as you, including those on another computer. It stops when you sign out.</p>
      <p className="mt-2 text-muted">Right-click its icon next to the clock to pause, quit, or choose whether it starts with Windows. To also run it when nobody is signed in, choose <b>Run as a background service</b> there.</p>
    </>}
  </Card>
}
