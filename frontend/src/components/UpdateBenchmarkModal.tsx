import { useEffect, useRef, useState } from 'react'
import { api, type SystemStatus } from '../api'
import { Button, ErrorNote } from './ui'

type BenchmarkResult = {
  tested: Record<string, boolean>
  verified: string[]
  decoding: Record<string, { cpu_fps: number; gpu_fps: number }>
  split_encode: Record<string, { base_fps: number; split_fps: number; size_ratio?: number }>
  verify: Record<string, { cpu_fps: number; gpu_fps: number }>
  cpu_encoders: Record<string, number>
  tested_version: string
}

/** Prompts after an update to benchmark GPU and CPU encoders so settings stay optimal. */
export default function UpdateBenchmarkModal({
  sys,
  staleUi,
  onDone,
}: {
  sys: SystemStatus | null | undefined
  staleUi: boolean
  onDone: () => void
}) {
  const ref = useRef<HTMLDialogElement>(null)
  const [testing, setTesting] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const [result, setResult] = useState<BenchmarkResult | null>(null)
  const [dismissed, setDismissed] = useState<string | null>(null)

  const version = sys?.version ?? ''
  const shouldOpen = !staleUi && !!sys?.hw_test_needed && dismissed !== version
  const open = shouldOpen || !!result

  useEffect(() => {
    const el = ref.current
    if (!el) return
    if (open && !el.open) el.showModal()
    if (!open && el.open) el.close()
  }, [open])

  if (!version) return null

  const run = () => {
    setTesting(true)
    setErr(null)
    api.post<BenchmarkResult>('/api/system/hardware-test')
      .then(r => { setResult(r); onDone() })
      .catch(e => setErr(String((e as Error).message)))
      .finally(() => setTesting(false))
  }

  const skip = () => {
    setDismissed(version)
    api.put('/api/settings/hw_test_dismissed_version', { value: version })
      .catch(() => {})
      .finally(onDone)
  }

  const finish = () => {
    setResult(null)
    setDismissed(version)
    onDone()
  }

  return (
    <dialog
      ref={ref}
      aria-labelledby="update-bench-title"
      onCancel={e => { e.preventDefault(); if (!testing) { if (result) finish(); else skip() } }}
      className="m-auto w-[min(36rem,calc(100vw-1.5rem))] max-h-[calc(100dvh-1.5rem)] overflow-hidden rounded-xl border border-line bg-panel text-fg p-0 backdrop:bg-black/60"
    >
      <div className="flex flex-col max-h-[calc(100dvh-1.75rem)]">
        <header className="px-5 pt-5 pb-3 border-b border-line">
          <h2 id="update-bench-title" className="text-lg font-semibold">
            {result ? `Encoders tested for v${version}` : `Updated to v${version} — Test your encoders`}
          </h2>
          <p className="mt-1 text-sm text-muted">
            {result
              ? 'Your graphics card and processor speeds are saved and active.'
              : 'Right after an update, please test your GPU and CPU encoders to make sure you are getting the best performance. Uses short generated clips and takes about a minute.'}
          </p>
        </header>
        <div className="flex-1 overflow-auto p-5 text-sm space-y-3">
          <ErrorNote error={err} />
          {!result && (
            <p className="text-muted">
              This checks available graphics encoders, processor encoders (<code className="text-fg">x265_10bit</code>, <code className="text-fg">svt_av1_10bit</code>, <code className="text-fg">x264</code>), 4K hardware decoding, 4K split-frame encoding, and CUDA file verification.
            </p>
          )}
          {testing && (
            <p role="status" className="text-accent">
              Testing GPU and CPU encoders, please wait…
            </p>
          )}
          {result && (
            <div className="space-y-2.5">
              <div>
                <div className="text-xs uppercase tracking-wider text-muted mb-1">Graphics card</div>
                <p>Ready: <b>{result.verified.join(', ') || 'none'}</b></p>
              </div>
              {Object.keys(result.cpu_encoders).length > 0 && (
                <div>
                  <div className="text-xs uppercase tracking-wider text-muted mb-1">Processor</div>
                  <p>{Object.entries(result.cpu_encoders).map(([k, fps]) => `${k} (${fps.toFixed(0)} fps)`).join(', ')}</p>
                </div>
              )}
              {Object.entries(result.decoding).map(([name, s]) => (
                <p key={name}>4K decode ({name}): {s.cpu_fps.toFixed(0)} fps CPU, <b>{s.gpu_fps.toFixed(0)} fps</b> GPU</p>
              ))}
              {Object.entries(result.split_encode).map(([name, s]) => {
                const faster = s.base_fps > 0 && s.split_fps > 0 ? Math.round((1 - s.base_fps / s.split_fps) * 100) : 0
                return <p key={name}>4K split-frame ({name}): {s.base_fps.toFixed(0)} fps default, <b>{s.split_fps.toFixed(0)} fps</b> split-frame{faster > 0 ? ` (${faster}% faster)` : ''}</p>
              })}
              {Object.entries(result.verify).map(([name, s]) => (
                <p key={name}>4K file check ({name.toUpperCase()}): {s.cpu_fps.toFixed(0)} fps CPU, <b>{s.gpu_fps.toFixed(0)} fps</b> GPU</p>
              ))}
            </div>
          )}
        </div>
        <footer className="flex items-center justify-end gap-2 px-5 py-3 border-t border-line">
          {!result ? (
            <>
              <Button disabled={testing} onClick={skip}>Skip for this version</Button>
              <Button kind="primary" disabled={testing} onClick={run}>
                {testing ? 'Testing, up to two minutes…' : 'Test GPU & CPU encoders'}
              </Button>
            </>
          ) : (
            <Button kind="primary" onClick={finish}>Continue</Button>
          )}
        </footer>
      </div>
    </dialog>
  )
}
