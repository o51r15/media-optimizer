import { useState } from 'react'
import { api } from '../api'
import { Button, Card } from './ui'
import { usePoll } from './hooks'

/** Says once what happened to the settings of the older "Media Optimizer (my account)" (see movein.py). */
export default function MovedNotice() {
  const { data } = usePoll(() => api.get<{ moved_in?: string | null }>('/api/settings'), 0)
  const [seen, setSeen] = useState(false)
  if (seen || !data?.moved_in) return null
  return <Card title="Your settings were brought over" className="mb-4 text-sm">
    <p className="mb-3 break-words" role="status">{data.moved_in}</p>
    <Button onClick={() => api.put('/api/settings/moved_in', { value: null }).then(() => setSeen(true))}>OK</Button></Card>
}
