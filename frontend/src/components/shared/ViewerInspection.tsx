import { useEffect, useId, useRef, useState } from 'react'
import type { Dispatch, SetStateAction } from 'react'
import type { PluginContext } from 'molstar/lib/mol-plugin/context'
import { describeAtom, geometry, requiredAtoms, scopes, selectScope } from './inspectAtoms'
import type { AtomLoci, Measure, Scope, SegmentIndex } from './inspectAtoms'
import type { ViewerAtomLabel } from './ViewerAtomLabels'
import s from '@/styles/shared.module.css'
import css from './StructureViewer.module.css'

type State = 'empty' | 'loading' | 'error' | 'ready'
type Mode = 'off' | 'select' | 'label' | Measure
type LabelStyle = 'identity' | 'coordinates'
type Pick = {loci: AtomLoci; id: number; label: string}
type Result = {ref: string; type: Measure; value: number; label: string}
type Selection = {label: string; size: number; ids: number[]}

export default function ViewerInspection({ state, plugin, busy, segments, labels, onLabels }: {
  state: State; plugin?: PluginContext; busy: boolean; segments: WeakMap<object, SegmentIndex>
  labels: ViewerAtomLabel[]; onLabels: Dispatch<SetStateAction<ViewerAtomLabel[]>>
}) {
  const form = useId()
  const [mode, setMode] = useState<Mode>('off')
  const [scope,setScope] = useState<Scope>('atom')
  const [selected,setSelected] = useState<Selection | null>(null)
  const [picks,setPicks] = useState<Pick[]>([])
  const [results,setResults] = useState<Result[]>([])
  const [labelStyle,setLabelStyle] = useState<LabelStyle>('identity')
  const [error,setError] = useState('')
  const [measuring,setMeasuring] = useState(false)
  const current = useRef({ mode,scope,busy,labelStyle })
  const pool = useRef<Pick[]>([])
  const running = useRef(false)
  const nextLabel = useRef(0)
  useEffect(() => { current.current = {mode,scope,busy,labelStyle} },[mode,scope,busy,labelStyle])

  function clearPicks() {
    pool.current = []
    setPicks([])
    setSelected(null)
    setError('')
    plugin?.managers.interactivity.lociSelects.deselectAll()
  }

  useEffect(() => {
    if (state !== 'ready' || !plugin) return
    let disposed = false
    const subscription = plugin.behaviors.interaction.click.subscribe(async event => {
      const {mode,scope,busy,labelStyle} = current.current
      if (disposed || mode === 'off' || busy || running.current || plugin.isBusy) return
      running.current = true
      try {
        const api = await import('./molstarRuntime')
        if (disposed || current.current.mode !== mode || current.current.busy || event.button !== api.ButtonsType.Flag.Primary ||
            event.modifiers.alt || event.modifiers.control || event.modifiers.shift || event.modifiers.meta) return
        const {StructureElement,Unit,StructureProperties,Bond,Loci} = api
        const raw = event.current.loci
        const loci = Loci.normalize(raw,'element',true)
        if (!StructureElement.Loci.is(loci) || StructureElement.Loci.isEmpty(loci)) {
          setError('No atom at this point. Click an atom sphere.'); return
        }
        let atomLoci = loci
        if (Bond.isLoci(raw) && event.position && StructureElement.Loci.size(loci) === 2) {
          const endpoints: {loci:AtomLoci; distance:number}[] = []
          for (const {unit,indices} of loci.elements) {
            api.OrderedSet.forEach(indices,index=>{
              const xyz=unit.conformation.position(unit.elements[index],api.Vec3())
              endpoints.push({loci:StructureElement.Loci(loci.structure,[{unit,indices:api.OrderedSet.ofSingleton(index)}]),distance:api.Vec3.distance(xyz,event.position!)})
            })
          }
          endpoints.sort((a,b)=>a.distance-b.distance)
          if (endpoints.length === 2 && endpoints[1].distance-endpoints[0].distance > .18) atomLoci=endpoints[0].loci
        }
        if (StructureElement.Loci.size(atomLoci) !== 1) {
          setError('Pick an atom sphere. Switch to Atoms to display spheres without bonds.'); return
        }
        const loc = StructureElement.Loci.getFirstLocation(atomLoci)!
        if (!Unit.isAtomic(loc.unit)) return
        setError('')
        const pick = {loci:atomLoci, ...describeAtom(api,loc)}
        const selectors = plugin.managers.interactivity.lociSelects
        if (mode === 'select') {
          const hit = selectScope(api,atomLoci,scope,segments.get(loc.unit.model))
          const ids: number[] = []
          StructureElement.Loci.forEachLocation(hit, entry => { if (ids.length < 48) ids.push(StructureProperties.atom.id(entry)) })
          selectors.deselectAll(); selectors.select({loci:hit},false)
          setSelected({label:pick.label,size:StructureElement.Loci.size(hit),ids:ids.sort((a,b)=>a-b)})
          return
        }
        if (mode === 'label') {
          const xyz = loc.unit.conformation.position(loc.element,api.Vec3())
          const identity = `#${pick.id} ${pick.label}`
          const label = labelStyle === 'coordinates' ? `${identity} · (${xyz.map(x=>x.toFixed(2)).join(', ')}) Å` : identity
          const captured = {id:++nextLabel.current, text:label, point:xyz, model:loc.unit.model}
          if (!disposed) onLabels(existing=>[...existing,captured])
          return
        }
        let stack = pool.current
        if (stack.length >= requiredAtoms[mode]) stack = []
        if (stack.some(atom => StructureElement.Loci.areEqual(atomLoci,atom.loci))) {
          setError('Pick a different atom for this measurement.'); return
        }
        stack = [...stack,pick]
        pool.current = stack
        setPicks(stack)
        selectors.deselectAll(); for (const atom of stack) selectors.select({loci:atom.loci},false)
        if (stack.length !== requiredAtoms[mode]) return
        setMeasuring(true)
        const value = geometry(api,stack.map(atom=>atom.loci),mode)
        const [a,b,c,d] = stack.map(atom=>atom.loci)
        const manager = plugin.managers.structure.measurement
        const label = stack.map(atom=>`#${atom.id} ${atom.label}`).join(' → ')
        const formatted = `${value.toFixed(2)} ${mode === 'distance' ? 'Å' : '°'}`
        const options = { customText:formatted }
        const created = mode === 'distance' ? await manager.addDistance(a,b,options) : mode === 'angle' ?
          await manager.addAngle(a,b,c,options) : await manager.addDihedral(a,b,c,d,options)
        if (!created) throw new Error('Could not display this measurement on the structure.')
        if (!disposed) setResults(existing=>[...existing,{ref:created.selection.ref,type:mode,value,label}])
      } catch (cause) {
        if (!disposed) setError(cause instanceof Error ? cause.message : 'Could not inspect that atom.')
      } finally { running.current = false; if (!disposed) setMeasuring(false) }
    })
    return () => { disposed = true; subscription.unsubscribe() }
  },[state, plugin, segments, onLabels])

  const disabled = busy || measuring
  async function remove(ref: string) {
    if (!plugin || disabled) return
    setMeasuring(true)
    try {
      await plugin.state.data.build().delete(ref).commit({revertOnError:true})
      setResults(rows=>rows.filter(row=>row.ref!==ref))
      setError('')
    } catch { setError('Could not remove the measurement.') }
    finally { setMeasuring(false) }
  }

  return <details className={css.scenes} onToggle={event => {
    if (!event.currentTarget.open && !measuring) { setMode('off'); if (mode !== 'off') clearPicks() }
  }}>
    <summary>Advanced · Selection and measurements</summary>
    <section className={css.sceneBody} aria-label="Selection and measurements">
      {state !== 'ready' ? <p role="status">{{ empty:'Load a structure to inspect its atoms.',
        loading:'Wait for the structure to finish loading.',error:'Load another structure to inspect its atoms.' }[state]}</p> : <>
        <p>Click atom spheres in the canvas. Choose the Atoms representation for precise picks without bonds. Picks, labels, and measurements stay in this Viewer session.</p>
        <div className={css.sceneFields}>
          <div className={s.formGroup}><label className={s.label} htmlFor={form+'-mode'}>Canvas tool</label>
            <select className={s.select} id={form+'-mode'} disabled={disabled} value={mode} onChange={event=>{
              clearPicks(); setMode(event.target.value as Mode)
            }}><option value="off">Navigate</option><option value="select">Select atoms</option><option value="label">Label atoms</option>
              <option value="distance">Distance</option><option value="angle">Angle</option><option value="dihedral">Dihedral</option></select></div>
          {mode === 'select' && <div className={s.formGroup}><label className={s.label} htmlFor={form+'-scope'}>Selection scope</label>
            <select className={s.select} id={form+'-scope'} disabled={disabled} value={scope} onChange={event=>{
              clearPicks(); setScope(event.target.value as Scope)
            }}>{scopes.map(([id,label])=><option value={id} key={id}>{label}</option>)}</select></div>}
          {mode === 'label' && <div className={s.formGroup}><label className={s.label} htmlFor={form+'-label-style'}>Label content</label>
            <select className={s.select} id={form+'-label-style'} disabled={disabled} value={labelStyle}
              onChange={event=>setLabelStyle(event.target.value as LabelStyle)}>
              <option value="identity">Atom identity</option><option value="coordinates">Atom identity and coordinates</option>
            </select></div>}
        </div>
        {mode === 'select' && (selected ? <div className={css.sceneBody} role="status" aria-label="Current selection">
          <p>{selected.size} {selected.size === 1 ? 'atom' : 'atoms'} selected · {selected.label}</p>
          <p>Atom IDs: {selected.ids.join(', ')}{selected.size > selected.ids.length ? ' (first 48)' : ''}</p>
        </div> : <p>Pick the starting atom. An author chain can span multiple PDB segments. Molecule scope follows the Viewer’s covalent bond graph, including inferred bonds.</p>)}
        {mode === 'label' && <p>Pick an atom to place a label in the canvas. Remove individual labels from the list below.</p>}
        {mode !== 'off' && mode !== 'select' && mode !== 'label' && <p role="status">{picks.length} / {requiredAtoms[mode]} atoms picked{picks.length ? ` · ${picks.map(pick=>`#${pick.id}`).join(' → ')}` : ''}</p>}
        {mode !== 'off' && mode !== 'label' && <div className={css.sceneActions}>
          <button type="button" className={s.btnSecondary} disabled={disabled || (!selected && !picks.length && !error)} onClick={clearPicks}>Clear picks</button>
        </div>}
        {!!results.length && <ul className={css.measurementList} aria-label="Saved measurements">{results.map((row,index)=><li key={row.ref}>
          <div><strong>{row.type[0].toUpperCase()+row.type.slice(1)} · {row.value.toFixed(2)} {row.type === 'distance' ? 'Å' : '°'}</strong><p>{row.label}</p></div>
          <button type="button" className={s.btnSecondary} aria-label={`Remove measurement ${index+1}`} disabled={disabled} onClick={()=>void remove(row.ref)}>Remove</button>
        </li>)}</ul>}
        {!!labels.length && <ul className={css.measurementList} aria-label="Atom labels">{labels.map((row,index)=><li key={row.id}>
          <p>{row.text}</p>
          <button type="button" className={s.btnSecondary} aria-label={`Remove atom label ${index+1}`} disabled={disabled}
            onClick={()=>onLabels(rows=>rows.filter(label=>label.id!==row.id))}>Remove</button>
        </li>)}</ul>}
        {error && <p className={css.sceneError} role="alert">{error}</p>}
      </>}
    </section>
  </details>
}
