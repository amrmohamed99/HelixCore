import { useEffect, useId, useLayoutEffect, useState } from 'react'
import type { PluginContext } from 'molstar/lib/mol-plugin/context'
import type { Representation } from 'molstar/lib/mol-repr/representation'
import s from '@/styles/shared.module.css'
import css from './StructureViewer.module.css'

const radii = [4, 6, 8, 12]
const atomLimit = 5000
type FocusStatus = { text: string; error?: boolean }

export default function ViewerFocusDetail({plugin,busy}: {plugin:PluginContext;busy:boolean}) {
  const id = useId()
  const [enabled,setEnabled]=useState(false)
  const [radius,setRadius]=useState(6)
  const [status,setStatus]=useState<FocusStatus>({text:''})
  const selection=plugin.managers.structure.selection
  const [hasSelection,setHasSelection]=useState(()=>selection.elementCount()>0)
  useEffect(()=>{
    const sub=selection.events.changed.subscribe(()=>setHasSelection(selection.elementCount()>0))
    return ()=>sub.unsubscribe()
  },[selection])
  const running=enabled&&!busy
  useLayoutEffect(() => {
    const canvas=plugin.canvas3d
    if (!running || !canvas) return
    let disposed=false, dirty=true, drawing=false
    let timer: ReturnType<typeof setTimeout> | undefined
    let live: Representation.Any | undefined

    // This representation is added directly to the viewport, not the state
    // tree. It is read-only, unpickable and is not captured by scene recall.
    function replace(next?: Representation.Any) {
      const previous=live
      if (!next && !previous) return
      const manual=canvas!.props.camera.manualReset
      canvas!.setProps({camera:{manualReset:true}})
      try {
        if (next) canvas!.add(next)
        if (previous) canvas!.remove(previous)
        live=next
        canvas!.commit(true)
        canvas!.requestDraw()
      } finally {
        canvas!.setProps({camera:{manualReset:manual}})
        previous?.destroy()
      }
    }
    function schedule() {
      dirty=true
      if (disposed || drawing || timer!==undefined || canvas!.camera.transition.inTransition) return
      timer=setTimeout(() => {timer=undefined;void refresh()},120)
    }
    let lastCenter=canvas.camera.getSnapshot().target
    let topologyDirty=true
    async function refresh() {
      if (disposed || !dirty || canvas!.camera.transition.inTransition) return
      const center=canvas!.camera.getSnapshot().target
      if (!topologyDirty && Math.hypot(center[0]-lastCenter[0],center[1]-lastCenter[1],center[2]-lastCenter[2])<.35) {
        dirty=false
        return
      }
      dirty=false;drawing=true;topologyDirty=false;lastCenter=center
      let draft: Representation.Any | undefined
      try{
        const {StructureUniqueSubsetBuilder,Unit,Theme}=await import('./molstarRuntime')
        if (disposed) return
        // The focus tracks the primary coordinate model; it is not a pocket
        // predictor and does not merge the ligand into the receptor.
        const primary=plugin.managers.structure.hierarchy.current.trajectories[0]?.models[0]?.structures[0]
        const structure=primary && !primary.cell.state.isHidden ? primary.cell.obj?.data : undefined
        if (!structure) throw new Error('No primary structure is available for focus detail.')
        const hits=structure.lookup3d.find(center[0],center[1],center[2],radius)
        const builder=new StructureUniqueSubsetBuilder(structure)
        for(let i=0;i<hits.count;i++){
          const unit=hits.units[i]
          if(Unit.isAtomic(unit)) builder.addToUnit(unit.id,unit.elements[hits.indices[i]])
          if(builder.elementCount>atomLimit) throw new Error('Too many nearby atoms. Choose a smaller focus radius.')
        }
        if(builder.isEmpty){
          replace();setStatus({text:'No primary atoms within the focus radius.'});return
        }
        const data=builder.getStructure()
        const {registry,themes}=plugin.representation.structure
        const provider=registry.get('ball-and-stick')
        draft=provider.factory({webgl:canvas!.webgl,...themes},provider.getParams)
        draft.setTheme(Theme.create(themes,{structure:data},{
          colorTheme:{name:'element-symbol',params:{}},sizeTheme:{name:'physical',params:{}},
        }))
        await draft.createOrUpdate({quality:'low',sizeFactor:.32,ignoreHydrogens:false},data).run()
        if(disposed || topologyDirty) return
        draft.setState({pickable:false})
        replace(draft);draft=undefined
        setStatus({text:`${data.elementCount} nearby ${data.elementCount===1?'atom':'atoms'} in the primary structure.`})
      }catch(error){
        if(!disposed) {
          replace()
          setStatus({text:error instanceof Error?error.message:'Could not display focus detail.',error:true})
        }
      }finally{
        draft?.destroy()
        drawing=false
        if(dirty&&!disposed)schedule()
      }
    }
    const clock=canvas.didDraw.subscribe(() => {
      const target=canvas.camera.target
      if(dirty || Math.hypot(target[0]-lastCenter[0],target[1]-lastCenter[1],target[2]-lastCenter[2])>=.35) schedule()
    })
    const updates=plugin.state.data.events.changed.subscribe(() => {topologyDirty=true;schedule()})
    return ()=>{
      disposed=true
      clearTimeout(timer)
      clock.unsubscribe();updates.unsubscribe()
      replace()
    }
  },[plugin,running,radius])

  return <section className={css.displayCamera} aria-label="Focus detail">
    <h3 className={css.displayHeading}>Focus detail</h3>
    <p>Show primary-structure atoms near the camera focus as temporary ball and stick. Center on a selection from Sequence or Selection and measurements. Saved scenes and coordinates are unchanged.</p>
    <div className={css.sceneFields}>
      <div className={s.formGroup}><label className={s.label} htmlFor={id}>Focus detail radius</label>
        <select id={id} className={s.select} value={radius} disabled={busy} onChange={event=>{setStatus({text:''});setRadius(Number(event.target.value))}}>
          {radii.map(value=><option value={value} key={value}>{value} Å</option>)}
        </select></div>
    </div>
    <div className={css.sceneActions}>
      <button className={s.btnSecondary} type="button" aria-pressed={enabled} disabled={busy}
        onClick={()=>{setStatus({text:''});setEnabled(!enabled)}}>{enabled?'Hide focus detail':'Show focus detail'}</button>
      <button className={s.btnSecondary} type="button" disabled={busy||!hasSelection}
        onClick={()=>{
          if(selection.elementCount()>0) plugin.managers.camera.focusSphere(selection.getBoundary().sphere)
        }}>Center on selection</button>
      <p role={running&&status.error?'alert':'status'} className={running&&status.error?css.sceneError:undefined}>
        {!enabled?'Off':busy?'Paused while the Viewer is busy.':status.text||'Finding nearby atoms…'}</p>
    </div>
  </section>
}
