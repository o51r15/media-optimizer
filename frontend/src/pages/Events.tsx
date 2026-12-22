import { api } from '../api'
import { Page } from '../components/ui'
import { usePoll } from '../components/hooks'

type Ev = { id: number; ts: string; level: string; source: string; message: string }
export default function Events() {
  const { data } = usePoll(() => api.get<Ev[]>('/api/events'), 5000)
  const tone = (l: string) => l === 'error' ? 'text-bad' : l === 'warning' ? 'text-warn' : 'text-muted'
  return (
    <Page title="Events">
      <table className="w-full text-sm"><tbody>
        {data?.map(e => <tr key={e.id} className="border-t border-line align-top">
          <td className="py-1.5 pr-3 text-muted whitespace-nowrap">{e.ts}</td>
          <td className={`pr-3 ${tone(e.level)}`}>{e.level}</td><td className="pr-3 text-muted">{e.source}</td>
          <td className="break-words">{e.message}</td></tr>)}
      </tbody></table>
    </Page>
  )
}
