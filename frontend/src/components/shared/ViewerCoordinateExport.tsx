import { useEffect, useId, useRef, useState } from 'react'
import { triggerDownload } from '@/lib/export'
import s from '@/styles/shared.module.css'
import css from './StructureViewer.module.css'
import type { CoordinateScope } from './viewerCoordinates'
import type { RetainViewerExport } from '@/lib/portableProjects'

type ViewState = 'empty' | 'loading' | 'error' | 'ready'
type Result = { zip: ArrayBuffer; atomCount: number; layerCount: number }

export default function ViewerCoordinateExport({ state, busy, withSequence, onExport, onRetain }: {
  state: ViewState; busy: boolean; withSequence: boolean
  onExport: (scope: CoordinateScope, signal: AbortSignal) => Promise<Result>
  onRetain?: RetainViewerExport
}) {
  const id = useId()
  const request = useRef<AbortController | null>(null)
  const [scope, setScope] = useState<CoordinateScope>('represented')
  const [pending, setPending] = useState(false)
  const [status, setStatus] = useState('')
  const [error, setError] = useState('')
  useEffect(() => () => { request.current?.abort() }, [])

  async function download(retain = false) {
    if (state !== 'ready' || busy || request.current) return
    const controller = new AbortController()
    request.current = controller
    setPending(true); setStatus(''); setError('')
    try {
      const { zip, atomCount, layerCount } = await onExport(scope, controller.signal)
      controller.signal.throwIfAborted()
      const blob = new Blob([zip], { type: 'application/zip' })
      if (retain && onRetain) await onRetain('coordinates', blob, controller.signal)
      else triggerDownload(blob, `helix-viewer-${scope}.zip`)
      setStatus(`${retain ? 'Saved to project' : 'Download requested'}: ${atomCount.toLocaleString()} atoms in ${layerCount} ${layerCount === 1 ? 'layer' : 'layers'}.`)
    } catch (reason) {
      if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : 'Could not export the Viewer coordinates.')
    } finally {
      request.current = null
      if (!controller.signal.aborted) setPending(false)
    }
  }

  return <details className={css.scenes}>
    <summary>Advanced · Coordinate export</summary>
    <section className={css.sceneBody} aria-label="Viewer coordinate export">
      <p>Download a ZIP with one mmCIF per exported layer and a manifest. This is a coordinate snapshot, not the original structure file or a converted complex.</p>
      {state !== 'ready' ? <p role="status">{{
        empty: 'Load a structure to export Viewer coordinates.',
        loading: 'Wait for the structure to finish loading.',
        error: 'The structure could not be displayed. Load a valid structure before exporting.',
      }[state]}</p> : <>
        <div className={s.formGroup}>
          <label className={s.label} htmlFor={id}>Coordinate scope</label>
          <select id={id} className={s.select} value={scope} disabled={pending || busy} aria-describedby={id + '-scope'}
            onChange={event => { setScope(event.target.value as CoordinateScope); setStatus(''); setError('') }}>
            <option value="represented">Visible components</option>
            <option value="selected">Selected atoms</option>
          </select>
        </div>
        <p id={id + '-scope'}>{scope === 'represented'
          ? 'Includes atoms in components with a visible representation. Camera clipping and display-only atom filters are not applied.'
          : `Use ${withSequence ? 'Sequence or ' : ''}Selection and measurements to select atoms first.`}</p>
        <div className={css.sceneActions}>
          <button type="button" className={s.btnSecondary} disabled={busy || pending} onClick={() => void download()}>
            {pending ? 'Preparing coordinates…' : 'Download Viewer coordinates'}
          </button>
          {onRetain && <button type="button" className={s.btnSecondary} disabled={busy || pending}
            onClick={() => void download(true)}>Save coordinates to project</button>}
        </div>
        {status && <p role="status">{status}</p>}
        {error && <p className={css.sceneError} role="alert">{error}</p>}
      </>}
    </section>
  </details>
}
