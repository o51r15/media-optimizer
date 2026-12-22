import { Check, LoaderCircle, X } from 'lucide-react'
import { useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, type Job, mediaName, plural } from '../api'
import ConfirmDialog from '../components/ConfirmDialog'
import { Button, ErrorNote, Page } from '../components/ui'
import { JobList } from './Queue'
import { useKeepOriginals, usePoll } from '../components/hooks'

const URL = '/api/queue?status=review_required'

export default function Review() {
  // A job leaves Review as soon as saving begins. Keep the request visible until it finishes.
  const { data, error, refresh } = usePoll(() => api.get<Job[]>(URL), 2000)
  const [state, setState] = useState<string | null>(null)
  const [batch, setBatch] = useState<Set<number>>(() => new Set())
  const busy = batch.size > 0
  const keepOriginals = useKeepOriginals()
  const [selection, setSelection] = useState<Job[] | null>(null)
  const locked = useRef(new Set<number>())
  const [pending, setPending] = useState<Record<number, string>>({})
  const [errors, setErrors] = useState<Record<number, string>>({})
  const [finished, setFinished] = useState<Set<number>>(() => new Set())
  const rows = data?.filter(j => !finished.has(j.id)) ?? null
  const clean = selection ?? (rows ?? []).filter(j => j.content_verified && !j.message?.includes('\nWarnings: '))
  const decide = async (job: Job, action: 'approve' | 'reject') => {
    const id = job.id
    if (locked.current.has(id) || (action === 'approve' && keepOriginals === undefined)) return false
    locked.current.add(id)
    const label = action === 'approve' ? 'Checking and saving' : job.content_verified ? 'Checking before rejection' : 'Dismissing'
    setPending(prev => ({ ...prev, [id]: label }))
    setErrors(prev => ({ ...prev, [id]: '' }))
    try {
      const decision = action === 'approve' ? `approve?keep_original=${keepOriginals}` : 'reject'
      await api.post(`/api/jobs/${id}/${decision}`)
      setFinished(prev => new Set(prev).add(id))
      return true
    } catch (e) {
      setErrors(prev => ({ ...prev, [id]: `#${id} · ${mediaName(job)} — ${(e as Error).message}` }))
      return false
    } finally {
      locked.current.delete(id)
      setPending(prev => {
        const next = { ...prev }
        delete next[id]
        return next
      })
      refresh()
    }
  }
  const approve = async () => {
    if (!selection || busy || locked.current.size || keepOriginals === undefined) return
    setBatch(new Set(selection.map(j => j.id)))
    setSelection(null)
    let failed = 0
    try {
      for (const [i, j] of selection.entries()) {
        setState(`Approving ${i + 1} of ${selection.length}…`)
        if (!await decide(j, 'approve')) failed++
      }
      setState(`${selection.length - failed} approved${failed ? `, ${failed} could not be replaced (see History)` : ''}.`)
    } finally {
      setBatch(new Set())
    }
  }
  const reviewActions = (job: Job) => {
    const saving = pending[job.id]
    if (saving || batch.has(job.id)) return <span role="status" className="flex items-center gap-2 text-sm text-accent">
      <LoaderCircle className="animate-spin" size={15} /> {saving ?? 'Waiting for approval batch'}…
    </span>
    return <>
      <Button kind="primary" disabled={!!selection || !job.content_verified || keepOriginals === undefined}
        title={keepOriginals ? 'Move the original into the recovery folder' : 'Replace and permanently delete the original'}
        onClick={() => decide(job, 'approve')}>
        <Check size={14} /> {keepOriginals === false ? 'Approve, delete original' : 'Approve'}
      </Button>
      <Button disabled={!!selection} title={job.content_verified ? 'Discard the verified copy and keep the original' : 'Leave both files in place'}
        onClick={() => decide(job, 'reject')}><X size={14} /> {job.content_verified ? 'Reject' : 'Dismiss'}</Button>
    </>
  }
  return (
    <Page title="Review Required" actions={<>{state && <span role="status" className="text-sm text-muted">{state}</span>}
      {clean.length > 1 && !busy && <Button disabled={Object.keys(pending).length > 0 || keepOriginals === undefined} title="Approves every conversion that has no warnings" onClick={() => setSelection(clean)}>Approve all {clean.length} without warnings</Button>}</>}>
      <p className="text-sm text-muted mb-4">Only conversions with a saved content check can be approved. Play both files to compare them. The original is untouched until you approve.{' '}
        {keepOriginals === undefined ? 'Loading original file protection…' : keepOriginals ? 'Approve puts the new file in its place and moves the original into the recovery folder.' : <>Approve puts the new file in its place and <b className="font-medium text-warn">deletes the original for good</b>.</>} Reject deletes the converted file only if its contents still match. <Link to="/settings#originals" className="text-accent underline">Change this</Link></p>
      {Object.entries(errors).map(([id, message]) => message && <ErrorNote key={id} error={message} />)}
      {Object.entries(pending).map(([id, label]) => !rows?.some(j => j.id === Number(id)) &&
        <p key={id} role="status" className="mb-3 text-sm text-accent">#{id} · {label}… Large files can take several minutes. <Link className="underline" to="/queue">View queue</Link></p>)}
      {rows?.some(j => j.message?.includes('\nWarnings: ')) &&
        <p className="mb-3 text-sm text-warn">Approve all skips items with warnings. Review those individually.</p>}
      <JobList reviewActions={reviewActions} url={URL} mode="review" jobsData={{ data: rows, error, refresh }} />
      {selection && (
        <ConfirmDialog
          title={`Approve ${plural(clean.length, 'conversion')}?`}
          message={`Replace ${plural(clean.length, 'original')} with the converted files? ${keepOriginals ? 'The originals move to the recovery folder.' : 'The originals are deleted for good. This cannot be undone.'}`}
          confirmLabel={keepOriginals ? `Approve ${clean.length}` : `Approve and delete ${clean.length}`}
          confirmKind={keepOriginals ? 'primary' : 'danger'}
          busy={busy}
          onConfirm={approve}
          onCancel={() => setSelection(null)}
        />
      )}
    </Page>
  )
}
