import { useId, useState } from 'react'
import s from '@/styles/shared.module.css'
import css from './StructureViewer.module.css'
import { MAX_MAP_BYTES, measureDensity } from './densityMap'
import type { ViewerNotice } from './ViewerActivity'

export type DensityRecord = ReturnType<typeof measureDensity> & {
  name: string
  format: string
  count: number
  rawLevel: number
}

const fmt = (value: number) => Number(value.toPrecision(6)).toString()

export default function ViewerDensityMap({record, disabled, onLoad, onContour, onRemove, onFit, onActivity}: {
  record: DensityRecord | null
  disabled: boolean
  onLoad: (file: File) => Promise<DensityRecord>
  onContour: (rawLevel: number | null) => Promise<void>
  onRemove: () => Promise<void>
  onFit: () => Promise<void>
  onActivity?: (notice:ViewerNotice) => void
}) {
  const id = useId()
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [level, setLevel] = useState('')
  const [sigma, setSigma] = useState(false)
  const [shown, setShown] = useState(true)
  const [note, setNote] = useState('')
  const raw = record && (sigma ? record.mean + Number(level)*record.sigma : Number(level))
  const active = !!busy || disabled

  async function act(message: string, task: () => Promise<void>) {
    setError('')
    setNote('')
    setBusy(message)
    try { await task() }
    catch (err) {
      const message=err instanceof Error ? err.message : 'Could not display the density map.'
      setError(message)
      onActivity?.({level:'error',area:'Density map',message})
    }
    finally { setBusy('') }
  }

  return <details className={css.scenes}>
    <summary>Advanced · Density map</summary>
    <section className={css.sceneBody} aria-label="Density map">
      <p>Open one local CCP4/MRC or ASCII BRIX map. To overlay it, load the structure first and confirm both use the same coordinate frame.</p>
      <div className={s.formGroup}>
        <label className={s.label} htmlFor={id+'-file'}>Density map file</label>
        <input className={`${s.input} ${css.densityPicker}`} id={id+'-file'} type="file" accept=".ccp4,.mrc,.map,.brix,.omap" disabled={active} onChange={event => {
          const file = event.target.files?.[0]
          event.target.value = ''
          if (!file) return
          void act('Loading density map…', async () => {
            if (file.size > MAX_MAP_BYTES) throw new Error('Maps must be at most 40 MiB.')
            const loaded = await onLoad(file)
            onActivity?.({level:'success',area:'Density map',message:`${loaded.name} opened (${loaded.format}).`})
            setLevel(String(loaded.rawLevel))
            setSigma(false)
            setShown(true)
          })
        }} />
      </div>
      {busy && <p role="status">{busy}</p>}
      {error && <p className={css.sceneError} role="alert">{error}</p>}
      {!record ? !busy && <p>No density map loaded.</p> : <>
        <div>
          <p><strong>{record.name}</strong> · {record.format} · {record.count.toLocaleString('en-US')} voxels</p>
          <p>Raw range: {fmt(record.min)} to {fmt(record.max)} · Mean {fmt(record.mean)} · SD {fmt(record.sigma)}</p>
          <div className={css.densityHistogram} role="img"
            aria-label={`Raw histogram, 12 bins: ${record.histogram.join(', ')}`}>
            {record.histogram.map((count,i) => <span key={i} title={`${count} voxels`}
              style={{height:`${100*count/Math.max(...record.histogram)}%`}} />)}
          </div>
        </div>
        <div className={css.sceneFields}>
          <div className={s.formGroup}>
            <label className={s.label} htmlFor={id+'-units'}>Contour units</label>
            <select className={s.select} id={id+'-units'} disabled={active}
              value={sigma ? 'sigma' : 'raw'} onChange={event => {
                const next = event.target.value === 'sigma'
                const rawLevel = raw == null || !level.trim() || !Number.isFinite(raw) ? record.rawLevel : raw
                setSigma(next)
                setLevel(String(next ? (rawLevel-record.mean)/record.sigma : rawLevel))
              }}>
              <option value="raw">Map values</option>
              <option value="sigma">Normalized (σ)</option>
            </select>
          </div>
          <div className={s.formGroup}>
            <label className={s.label} htmlFor={id+'-level'}>Contour level</label>
            <input className={s.input} id={id+'-level'} type="number" step="any" disabled={active} value={level}
              onChange={event => setLevel(event.target.value)} />
          </div>
        </div>
        <p>{sigma ? `Normalized range: ${fmt((record.min-record.mean)/record.sigma)} to ${fmt((record.max-record.mean)/record.sigma)} σ. ` : ''}
          {shown ? `Applied contour: ${fmt(record.rawLevel)} map units${sigma ? ` (${fmt((record.rawLevel-record.mean)/record.sigma)} σ)` : ''}.` : 'Contour hidden.'}
        </p>
        <div className={css.sceneActions}>
          <button type="button" className={s.btnPrimary} disabled={active || !level.trim() || raw == null || !Number.isFinite(raw)}
            onClick={() => void act('Updating contour…', async () => {
              const outside = raw! <= record.min || raw! >= record.max
              await onContour(raw!)
              setShown(true)
              setNote(outside ? 'No surface: the contour must be inside the observed density range.' : 'Contour applied.')
            })}>Apply contour</button>
          <button type="button" className={s.btnSecondary} disabled={active || !shown}
            onClick={() => void act('Hiding contour…', async () => { await onContour(null); setShown(false) })}>Hide contour</button>
          <button type="button" className={s.btnSecondary} disabled={active}
            onClick={() => void act('Framing map…',onFit)}>Fit map</button>
          <button type="button" className={s.btnSecondary} disabled={active}
            onClick={() => void act('Removing density map…', onRemove)}>Remove map</button>
        </div>
        {note && <p role="status">{note}</p>}
      </>}
    </section>
  </details>
}
