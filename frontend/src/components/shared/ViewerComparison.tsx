import { useEffect, useId, useRef, useState } from 'react'
import type { PluginContext } from 'molstar/lib/mol-plugin/context'
import s from '@/styles/shared.module.css'
import css from './StructureViewer.module.css'
import { comparisonLayers, fitComparison, makeComparison, mountComparisonTile } from './comparisonViews'
import type { Comparison, ComparisonCanvas, ComparisonMode } from './comparisonViews'

type ViewState = 'empty' | 'loading' | 'error' | 'ready'

function ComparisonGrid({ comparison,onSettled }: {comparison: Comparison;onSettled:()=>void}) {
  const hosts = useRef<(HTMLDivElement | null)[]>([])
  const [view,setView] = useState<{pending:boolean;errors:Record<number,string>}>({pending:true,errors:{}})

  useEffect(() => {
    const abort = new AbortController()
    const signal = abort.signal
    const mounted: ComparisonCanvas[] = []
    const errors: Record<number,string> = {}
    let resize: ResizeObserver | undefined
    async function load() {
      // Create at most four contexts; all own temporary state and share
      // neither WebGL resources nor mutable scene state with the workbench.
      await Promise.all(comparison.tiles.map(async (tile,i) => {
        const host = hosts.current[i]
        if (!tile.snapshot || !host) return
        try {
          const result = await mountComparisonTile(host,comparison,tile.snapshot,signal)
          if (signal.aborted) result.plugin.dispose()
          else mounted.push(result)
        } catch (error) {
          if (!signal.aborted) errors[i] = error instanceof Error ? error.message : 'Could not render this comparison view.'
        }
      }))
      if (signal.aborted) return
      await fitComparison(mounted,comparison)
      if (signal.aborted) return
      const active = hosts.current.filter((host): host is HTMLDivElement => Boolean(host))
      resize = new ResizeObserver(() => {
        for (const {plugin} of mounted) plugin.handleResize()
        void fitComparison(mounted,comparison).catch(() => {
          if (!signal.aborted) setView({pending:false,errors:{...errors,[-1]:'Could not resize the comparison views.'}})
        })
      })
      for (const host of active) resize.observe(host)
      setView({pending:false,errors})
    }
    void load().catch(() => {
      if (!signal.aborted) setView({pending:false,errors:{[-1]:'Could not fit the comparison views.'}})
    }).finally(() => { if (!signal.aborted) onSettled() })
    return () => {
      abort.abort()
      resize?.disconnect()
      for (const {plugin} of mounted) plugin.dispose()
    }
  },[comparison,onSettled])

  return <>
    {view.pending && <p role="status">Rendering comparison views…</p>}
    {view.errors[-1] && <p role="alert" className={css.sceneError}>{view.errors[-1]}</p>}
    <div className={css.comparisonGrid} aria-busy={view.pending}>
      {comparison.tiles.map((tile,i)=><article className={css.comparisonCard} aria-label={tile.title} key={tile.title}>
        <h3 className={css.displayHeading}>{tile.title}</h3>
        {tile.snapshot && <div className={css.comparisonCanvas} role="img" aria-label={`3D preview of ${tile.title}`}
          ref={host=>{hosts.current[i]=host}} />}
        {view.errors[i] && <p role="alert" className={css.sceneError}>{view.errors[i]}</p>}
        {tile.missing.length > 0 && <p>No coordinates for {tile.missing.join(', ')} in this model.</p>}
      </article>)}
    </div>
  </>
}

function ComparisonControls({ plugin, busy }: {plugin:PluginContext; busy:boolean}) {
  const id = useId()
  const [mode,setMode] = useState<ComparisonMode>('layers')
  const [a,setA] = useState(1)
  const [b,setB] = useState(2)
  const [chosen,setChosen] = useState(0)
  const [comparison,setComparison] = useState<Comparison>()
  const [serial,setSerial] = useState(0)
  const [error,setError] = useState('')
  const [rendering,setRendering] = useState(false)
  const [onSettled] = useState(() => () => setRendering(false))
  const [layers,setLayers] = useState(() => comparisonLayers(plugin))
  useEffect(() => {
    const sub = plugin.managers.structure.hierarchy.behaviors.selection.subscribe(() => setLayers(comparisonLayers(plugin)))
    return () => sub.unsubscribe()
  },[plugin])
  const count = Math.max(1,...layers.map(layer=>layer.count))
  const canCompare = mode === 'layers' ? layers.length >= 2 : count >= 2
  const invalid = mode !== 'layers' && (a<1 || b<1 || a>count || b>count || a===b || !Number.isInteger(a) || !Number.isInteger(b))
  function renderComparison() {
    try {
      setComparison(makeComparison(plugin,mode,mode==='layers'?chosen:a,b))
      setSerial(previous=>previous+1)
      setRendering(true)
      setError('')
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Could not open comparison views.')
    }
  }
  return <>
    <p>Compare loaded layers or coordinate models using the same orientation and scale. Views are read-only snapshots; your main canvas stays unchanged.</p>
    <div className={css.sceneFields}>
      <div className={s.formGroup}><label className={s.label} htmlFor={id+'-mode'}>Compare by</label>
        <select id={id+'-mode'} className={s.select} value={mode} disabled={busy}
          onChange={event=>{setMode(event.target.value as ComparisonMode);setError('')}}>
          <option value="layers">Layer</option><option value="models">Coordinate model</option><option value="layer-models">Layer × model</option>
        </select></div>
      {mode==='layers' && count>1 && <div className={s.formGroup}><label className={s.label} htmlFor={id+'-layer-idx'}>Layer model</label>
        <input id={id+'-layer-idx'} className={s.input} type="number" min={0} max={count} placeholder="0 = current"
          value={Number.isNaN(chosen)?'':chosen} disabled={busy} onChange={event=>setChosen(event.target.valueAsNumber)}/></div>}
      {mode!=='layers' && ([[a,setA,'A'],[b,setB,'B']] as const).map(([value,update,letter])=>
        <div key={letter} className={s.formGroup}><label className={s.label} htmlFor={id+'-'+letter}>Model {letter}</label>
          <input id={id+'-'+letter} className={s.input} type="number" min={1} max={count} disabled={busy || count<2}
            value={Number.isNaN(value)?'':value}
            onChange={event=>update(event.target.valueAsNumber)}/></div>)}
    </div>
    {mode==='layers' && count>1 && <p>Enter 0 to use each layer's current model, or choose a model from 1 to {count}.</p>}
    {!canCompare && <p role="status">{mode==='layers'?'Add an overlay with a visible representation to compare layers.':'Load a structure or overlay with at least two coordinate models.'}</p>}
    {invalid && canCompare && <p role="status">Enter two different model numbers from 1 to {count}.</p>}
    {error && <p role="alert" className={css.sceneError}>{error}</p>}
    <div className={css.sceneActions}>
      <button className={s.btnPrimary} type="button" onClick={renderComparison}
        disabled={busy || rendering || !canCompare || invalid || (mode==='layers'&&(!Number.isInteger(chosen)||chosen<0||chosen>count))}>{comparison?'Update comparison':'Compare views'}</button>
      {comparison && <button className={s.btnSecondary} type="button"
        onClick={()=>{setComparison(undefined);setRendering(false);document.getElementById(id+'-mode')?.focus()}}>Close comparison</button>}
    </div>
    {comparison && <ComparisonGrid key={serial} comparison={comparison} onSettled={onSettled} />}
  </>
}

export default function ViewerComparison({ state,plugin,busy }: {state:ViewState;plugin?:PluginContext;busy:boolean}) {
  const [open,setOpen] = useState(false)
  return <details className={css.scenes} onToggle={event=>setOpen(event.currentTarget.open)}>
    <summary>Advanced · Compare views</summary>
    <section className={css.sceneBody} aria-label="Compare molecular views">
      {open && (state==='ready' && plugin ? <ComparisonControls plugin={plugin} busy={busy}/> :
        <p role="status">{{empty:'Load a structure to compare views.',loading:'Wait for the structure to finish loading.',
          error:'Load another structure to compare views.',ready:'The structure canvas is starting.'}[state]}</p>)}
    </section>
  </details>
}
