import { useEffect, useId, useRef, useState } from 'react'
import { triggerDownload } from '@/lib/export'
import s from '@/styles/shared.module.css'
import css from './StructureViewer.module.css'
import { figureValidation, maxFigureDpi, maxFigureEdge, minFigureDpi, minFigureEdge } from './viewerFigure'
import type { FigureOptions } from './viewerFigure'
import type { RetainViewerExport } from '@/lib/portableProjects'

type Output = { png: Blob; padded: boolean }
type FigureState = 'empty' | 'loading' | 'error' | 'ready'

export default function ViewerFigureExport({ state, busy, onExport, onRetain }: {
  state: FigureState; busy: boolean
  onExport: (options: FigureOptions, signal: AbortSignal) => Promise<Output>
  onRetain?: RetainViewerExport
}) {
  const id = useId()
  const active = useRef<AbortController | null>(null)
  const [width, setWidth] = useState('1920')
  const [height, setHeight] = useState('1080')
  const [dpi, setDpi] = useState('300')
  const [background, setBackground] = useState<FigureOptions['background']>('current')
  const [pending, setPending] = useState(false)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const options: FigureOptions = { width: Number(width), height: Number(height), dpi: Number(dpi), background }
  const invalid = figureValidation(options)
  const disabled = pending || busy
  useEffect(() => () => { active.current?.abort() }, [])

  function clear() { setNotice(''); setError('') }

  async function save(retain = false) {
    if (state !== 'ready' || disabled || invalid || active.current) return
    const request = new AbortController()
    active.current = request
    setPending(true); clear()
    try {
      const { png, padded } = await onExport(options, request.signal)
      request.signal.throwIfAborted()
      if (retain && onRetain) await onRetain('viewport', png, request.signal)
      else triggerDownload(png, `helix-viewport-${options.width}x${options.height}.png`)
      setNotice(`${retain ? 'Saved to project' : 'Download requested'}: ${options.width} × ${options.height} px at ${options.dpi} DPI.${padded ? ' Padding preserves the viewport framing.' : ''}`)
    } catch (reason) {
      if (!request.signal.aborted) setError(reason instanceof Error ? reason.message : 'Could not export the viewport PNG.')
    } finally {
      active.current = null
      if (!request.signal.aborted) setPending(false)
    }
  }

  return <details className={css.scenes}>
    <summary>Advanced · Figure export</summary>
    <section className={css.sceneBody} aria-label="Viewer figure export">
      <p>Export a viewport PNG without the app interface, orientation axes or text labels. Changing the aspect ratio adds padding instead of cropping. DPI sets print size, not pixel count.</p>
      <p>Ray rendering is not available in this export.</p>
      {state !== 'ready' ? <p role="status">{{
        empty: 'Load a structure or density map to export a figure.',
        loading: 'Wait for the structure to finish loading.',
        error: 'The scene could not be displayed. Load a valid scene before exporting.',
      }[state]}</p> : <>
        <div className={css.sceneFields}>
          {([
            ['width', 'Width (px)', width, setWidth, minFigureEdge, maxFigureEdge],
            ['height', 'Height (px)', height, setHeight, minFigureEdge, maxFigureEdge],
            ['dpi', 'Print DPI', dpi, setDpi, minFigureDpi, maxFigureDpi],
          ] as const).map(([key, label, value, set, min, max]) => <div key={key} className={s.formGroup}>
            <label className={s.label} htmlFor={id + key}>{label}</label>
            <input id={id + key} type="number" min={min} max={max} step={1} className={s.input} value={value}
              disabled={disabled} onChange={event => { set(event.target.value); clear() }} />
          </div>)}
          <div className={s.formGroup}>
            <label className={s.label} htmlFor={id + 'background'}>Image background</label>
            <select id={id + 'background'} className={s.select} value={background} disabled={disabled}
              onChange={event => { setBackground(event.target.value as FigureOptions['background']); clear() }}>
              <option value="current">Canvas color</option><option value="white">White</option><option value="transparent">Transparent</option>
            </select>
          </div>
        </div>
        <div className={css.sceneActions}>
          <button type="button" className={s.btnSecondary} disabled={disabled || !!invalid} onClick={() => void save()}>
            {pending ? 'Rendering viewport PNG…' : 'Download viewport PNG'}
          </button>
          {onRetain && <button type="button" className={s.btnSecondary} disabled={disabled || !!invalid}
            onClick={() => void save(true)}>Save viewport PNG to project</button>}
        </div>
        {invalid && <p role="status">{invalid}</p>}
        {notice && <p role="status">{notice}</p>}
        {error && <p role="alert" className={css.sceneError}>{error}</p>}
      </>}
    </section>
  </details>
}
