import { useEffect, useId, useState } from 'react'
import type { PluginContext } from 'molstar/lib/mol-plugin/context'
import s from '@/styles/shared.module.css'
import css from './StructureViewer.module.css'

const qualityOptions = [
  ['auto','Auto'], ['lowest','Lowest'], ['lower','Lower'], ['low','Low'], ['medium','Medium'],
  ['high','High'], ['higher','Higher'], ['highest','Highest'], ['custom','Custom'],
] as const
export type GeometryQuality = typeof qualityOptions[number][0]
export type LayerShape = 'cartoon'|'ball-and-stick'|'spacefill'|'line'|'gaussian-surface'|'molecular-surface'|'surface-wire'
export type StylePatch = { quality?: GeometryQuality; alpha?: number; multipleBonds?: 'off'|'symmetric'|'offset'; shape?:LayerShape;
  roughness?:number; backfaces?:boolean }
const shapes: [LayerShape,string][] = [
  ['cartoon','Cartoon'],['ball-and-stick','Ball and stick'],['spacefill','Spacefill'],['line','Bond lines'],
  ['gaussian-surface','Gaussian surface'],['molecular-surface','Molecular surface'],['surface-wire','Surface wireframe'],
]
type Row = {ref:string; name:string; type:string; shape:string; quality:GeometryQuality; opacity:number; bonds?:StylePatch['multipleBonds'];
  roughness?:number; backfaces?:boolean; transparent:boolean}
const noRows: Row[] = []

export default function ViewerRepresentationStyle({ plugin, disabled, onApply }: {
  plugin: PluginContext; disabled: boolean; onApply: (ref: string, type: string, patch: StylePatch) => Promise<void>
}) {
  const form = useId()
  const [rows,setRows] = useState(noRows)
  const [selected,setSelected] = useState('')
  const [pending,setPending] = useState(false)
  const [error,setError] = useState('')

  useEffect(() => {
    const hierarchy = plugin.managers.structure.hierarchy
    const refresh = () => {
      const next: Row[] = []
      for (const [i,structure] of hierarchy.current.structures.entries()) {
        if (structure.cell.state.isHidden) continue
        for (const component of structure.components) {
          if (component.cell.state.isHidden) continue
          for (const {cell} of component.representations) {
            const type = cell.params?.values.type
            if (!type || cell.state.isHidden || cell.status !== 'ok') continue
            const label = cell.obj?.label || type.name
            const name = [i===0?'Primary':'Overlay '+i,component.cell.obj?.label,label].filter(Boolean).join(' · ')
            const props = type.params ?? {}
            const quality = qualityOptions.some(([name])=>name===props.quality) ? props.quality as GeometryQuality : 'auto'
            const opacity = Math.round(100 * (typeof props.alpha==='number'?props.alpha:1))
            const bonds = ['off','symmetric','offset'].includes(props.multipleBonds) ? props.multipleBonds as Row['bonds'] : undefined
            const shape = type.name==='molecular-surface'&&props.visuals?.includes('molecular-surface-wireframe') ? 'surface-wire' : type.name
            const lit = ['cartoon','ball-and-stick','spacefill','gaussian-surface','molecular-surface'].includes(shape) && props.ignoreLight!==true
            const roughness = lit && Number.isFinite(props.material?.roughness) ? Math.round(100*props.material.roughness) : undefined
            const backfaces = ['gaussian-surface','molecular-surface'].includes(shape) && typeof props.doubleSided==='boolean'
              ? props.doubleSided && props.transparentBackfaces==='on' : undefined
            next.push({ref:cell.transform.ref,name,type:type.name,shape,quality,opacity,bonds,roughness,backfaces,transparent:opacity<100})
          }
        }
      }
      setRows(previous => previous.length===next.length && previous.every((row,i)=> {
        const other=next[i]
        return row.ref===other.ref && row.name===other.name && row.type===other.type && row.shape===other.shape &&
          row.quality===other.quality && row.opacity===other.opacity && row.bonds===other.bonds &&
          row.roughness===other.roughness && row.backfaces===other.backfaces && row.transparent===other.transparent
      }) ? previous : next)
    }
    const sub = hierarchy.behaviors.selection.subscribe(refresh)
    return () => sub.unsubscribe()
  },[plugin])

  const target = rows.find(row=>row.ref===selected) ?? rows[0]
  async function apply(patch: StylePatch) {
    if (!target || disabled || pending) return
    setPending(true);setError('')
    try { await onApply(target.ref,target.type,patch) }
    catch (cause) { setError(cause instanceof Error ? cause.message : 'Could not update the representation.') }
    finally { setPending(false) }
  }
  const locked = disabled || pending
  return <section className={css.displayCamera} aria-label="Representation appearance">
    <h3 className={css.displayHeading}>Representation appearance</h3>
    {target ? <>
      <p>Adjust one visible representation at a time so an overlay can stay opaque behind or inside a translucent surface. Saved scenes capture these styles.</p>
      <div className={css.sceneFields}>
        <div className={s.formGroup}><label className={s.label} htmlFor={form+'-rep'}>Style target</label>
          <select className={s.select} id={form+'-rep'} title={target.name} disabled={locked} value={target.ref}
            onChange={event=>{setSelected(event.target.value);setError('')}}>
            {rows.map((row,i)=><option key={row.ref} value={row.ref}>{i+1}. {row.name}</option>)}
          </select><p>{target.name}</p></div>
        <div className={s.formGroup}><label className={s.label} htmlFor={form+'-shape'}>Layer representation</label>
          <select className={s.select} id={form+'-shape'} disabled={locked}
            value={shapes.some(([value])=>value===target.shape)?target.shape:''}
            onChange={event=>void apply({shape:event.target.value as LayerShape})}>
            <option value="" disabled>Existing representation</option>
            {shapes.map(([value,label])=><option key={value} value={value}>{label}</option>)}
          </select></div>
        <div className={s.formGroup}><label className={s.label} htmlFor={form+'-quality'}>Geometry detail</label>
          <select className={s.select} id={form+'-quality'} disabled={locked} value={target.quality}
            onChange={event=>void apply({quality:event.target.value as GeometryQuality})}>
            {qualityOptions.filter(([value])=>value!=='custom'||target.quality===value).map(([value,label])=>
              <option disabled={value==='custom'} key={value} value={value}>{label}</option>)}
          </select></div>
        <div className={s.formGroup}><label className={s.label} htmlFor={form+'-opacity'}>Opacity</label>
          <select className={s.select} id={form+'-opacity'} disabled={locked} value={target.opacity}
            onChange={event=>void apply({alpha:Number(event.target.value)/100})}>
            {[...new Set([100,90,80,70,60,50,40,30,20,10,target.opacity])].sort((a,b)=>b-a).map(value=>
              <option disabled={value<10} key={value} value={value}>{value}%</option>)}
          </select></div>
        {target.bonds && <div className={s.formGroup}><label className={s.label} htmlFor={form+'-bonds'}>Multiple bonds</label>
          <select className={s.select} id={form+'-bonds'} disabled={locked} value={target.bonds}
            onChange={event=>void apply({multipleBonds:event.target.value as Row['bonds']})}>
            <option value="off">Single stroke</option><option value="symmetric">Parallel</option><option value="offset">Offset</option>
          </select></div>}
      </div>
      {(target.roughness!==undefined || target.backfaces!==undefined) && <div className={css.sceneFields}>
        {target.roughness!==undefined && <div className={s.formGroup}><label className={s.label} htmlFor={form+'-finish'}>Lighting finish</label>
          <select className={s.select} id={form+'-finish'} disabled={locked} value={target.roughness}
            onChange={event=>void apply({roughness:Number(event.target.value)/100})}>
            {[[100,'Matte'],[60,'Soft highlights'],[20,'Sharp highlights']].map(([value,label])=><option key={value} value={value}>{label}</option>)}
            {![100,60,20].includes(target.roughness)&&<option value={target.roughness} disabled>Custom roughness · {target.roughness}%</option>}
          </select></div>}
        {target.backfaces!==undefined && <div className={s.formGroup}><label className={s.label} htmlFor={form+'-sides'}>Surface faces</label>
          <select className={s.select} id={form+'-sides'} disabled={locked} value={target.backfaces?'both':'front'}
            onChange={event=>void apply({backfaces:event.target.value==='both'})}>
            <option value="front">Front faces</option><option value="both">Both faces</option>
          </select><p>{target.transparent?'Both faces shade the back of the translucent shell.':'Lower opacity to see the back of a closed surface.'}</p></div>}
      </div>}
      {target.shape==='line' && <p>Bond lines use the canvas Edge smoothing setting.</p>}
      {pending && <p role="status">Updating representation…</p>}
    </> : <p role="status">Choose a representation such as Atoms or Ball and stick to adjust its appearance.</p>}
    {error && <p role="alert" className={css.sceneError}>{error}</p>}
  </section>
}
