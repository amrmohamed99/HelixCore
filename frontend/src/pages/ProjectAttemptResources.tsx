import { useEffect, useState } from 'react'
import { readAttemptResources } from '@/lib/portableProjects'
import type { AttemptResources } from '@/lib/portableProjects'
import p from './ProjectRun.module.css'

export default function ProjectAttemptResources({ project, attempt }: { project: string; attempt: string }) {
  const [open, setOpen] = useState(false)
  const [result, setResult] = useState<AttemptResources | null>(null)
  const [failure, setFailure] = useState('')
  useEffect(() => {
    if (!open) return
    const controller = new AbortController()
    readAttemptResources(project, attempt, controller.signal).then(resources => {
      if (!controller.signal.aborted) setResult(resources)
    }).catch((error: Error) => {
      if (!controller.signal.aborted) setFailure(error.message)
    })
    return () => controller.abort()
  }, [project, attempt, open])

  return <details className={p.attemptResources} onToggle={event => {
    const next = event.currentTarget.open
    if (!next) { setResult(null); setFailure('') }
    setOpen(next)
  }}>
    <summary className={p.summary}>Process resources</summary>
    {failure ? <p role="alert" className={p.muted}>Could not read process samples. {failure}</p>
      : !result ? <p role="status" className={p.muted}>Loading process samples…</p>
      : result.stages.length === 0 ? <p className={p.muted}>No usable process samples were recorded for this attempt.</p>
      : <div className={p.resourceContent} role="group" aria-label="Attempt process samples">
        {result.stages.map(stage => <section key={stage.phase} className={p.resourceStage} aria-label={stage.phase === 'autogrid' ? 'AutoGrid' : 'Docking'}>
          <strong>{stage.phase === 'autogrid' ? 'AutoGrid' : 'Docking'}</strong>
          <dl className={p.resourceMetrics}>
            <div><dt>Observed CPU time</dt><dd>{stage.observed_cpu_seconds == null ? 'Unavailable' : `${stage.observed_cpu_seconds.toFixed(2)} CPU s`}</dd></div>
            <div><dt>Highest sampled RSS</dt><dd>{(stage.peak_sampled_rss_bytes / (1024 * 1024)).toFixed(1)} MiB</dd></div>
            <div><dt>Samples</dt><dd>{stage.samples}</dd></div>
          </dl>
        </section>)}
        <p className={p.muted}>Direct process only. CPU time may exceed elapsed time. Samples can miss brief peaks; RSS is resident memory.</p>
      </div>}
  </details>
}
