import { useEffect, useId, useRef, useState } from 'react'
import type { Canvas3D } from 'molstar/lib/mol-canvas3d/canvas3d'
import type { Camera } from 'molstar/lib/mol-canvas3d/camera'
import s from '@/styles/shared.module.css'
import css from './StructureViewer.module.css'

type Clip = Pick<Camera.Snapshot,'radius'|'radiusMax'|'clipFar'|'minFar'>
const zoomRadii = [4,6,8,12,20]
const slabWidths = [8,12,16,20,30]
const clipping = ({radius,radiusMax,clipFar,minFar}: Camera.Snapshot): Clip => ({radius,radiusMax,clipFar,minFar})
const distance = ({position,target}: Camera.Snapshot) =>
  Math.hypot(position[0]-target[0],position[1]-target[1],position[2]-target[2])

export default function ViewerCameraTools({ canvas, disabled }: {canvas: Canvas3D; disabled:boolean}) {
  const id = useId()
  const fullDepth = useRef<Clip>()
  const applied = useRef<number>()
  const [width,setWidth] = useState('')
  const [active,setActive] = useState<number>()
  const [motion,setMotion] = useState<'reset'|'instant'|'smooth'>('reset')
  const [error,setError] = useState('')

  useEffect(() => {
    const sub=canvas.camera.stateChanged.subscribe(() => {
      const current=applied.current
      if (current === undefined) return
      const {radius,clipFar,minFar} = canvas.camera.transition.target
      if (Math.abs(radius-current/2)<1e-6 && clipFar && minFar===0) return
      // A fit, scene recall or focus gesture can establish a new clipping range.
      // Do not keep showing a slab as active if the camera no longer uses it.
      applied.current=undefined
      fullDepth.current=undefined
      setActive(undefined)
    })
    return ()=>sub.unsubscribe()
  },[canvas])

  function slab(value: number) {
    const {camera}=canvas
    if (!Number.isFinite(value) || value<0.2 || value>2000) {
      setError('Enter a depth from 0.2 to 2000 Å.'); return
    }
    const snapshot = camera.transition.inTransition ? camera.transition.target : camera.getSnapshot()
    const radius=value/2
    const radiusMax=Math.max(snapshot.radiusMax,radius)
    if (distance(snapshot)-radius<Math.min(radiusMax,snapshot.minNear)+0.01) {
      setError('The near plane would be too close to the camera. Zoom out or choose a thinner slab.'); return
    }
    fullDepth.current ??= clipping(snapshot)
    applied.current=value
    camera.setState({radius,radiusMax,clipFar:true,minFar:0},0)
    canvas.requestDraw()
    setActive(value);setWidth(String(value));setError('')
  }

  function restoreDepth() {
    const previous=fullDepth.current
    if (!previous) return
    applied.current=undefined;fullDepth.current=undefined
    canvas.camera.setState(previous,0)
    canvas.requestDraw()
    setActive(undefined)
    setError('')
  }

  function zoom(value: string) {
    if (!value) return
    const {camera}=canvas
    const durationMs=motion==='instant'?0:motion==='smooth'?750:canvas.props.cameraResetDurationMs
    if (value === 'fit') {
      // Fitting defines a new full-view clipping range as well as camera framing.
      fullDepth.current=undefined;applied.current=undefined;setActive(undefined)
      canvas.requestCameraReset({snapshot:{clipFar:true,minFar:0},durationMs})
      setError('');return
    }
    const snapshot=camera.getSnapshot()
    const focus={...snapshot,...camera.getFocus(snapshot.target,Number(value))}
    if (applied.current !== undefined && distance(focus)-applied.current/2 <
        Math.min(snapshot.radiusMax,snapshot.minNear)+0.01) {
      setError('That zoom would bring the camera inside the active slab. Restore full depth or narrow the slab first.'); return
    }
    camera.setState({position:focus.position},durationMs)
    canvas.requestDraw()
    setError('')
  }

  return <div className={css.displayCamera}>
    <div className={css.sceneFields}>
      <div className={s.formGroup}><label className={s.label} htmlFor={id+'-zoom'}>Zoom around focus</label>
        <select className={s.select} id={id+'-zoom'} value="" disabled={disabled} onChange={e=>zoom(e.target.value)}>
          <option value="">Choose framing…</option>
          <option value="fit">Fit entire view</option>
          {zoomRadii.map(radius=><option key={radius} value={radius}>{radius} Å radius</option>)}
        </select>
      </div>
      <div className={s.formGroup}><label className={s.label} htmlFor={id+'-motion'}>Zoom transition</label>
        <select className={s.select} id={id+'-motion'} value={motion} disabled={disabled}
          onChange={event=>setMotion(event.target.value==='instant'?'instant':event.target.value==='smooth'?'smooth':'reset')}>
          <option value="reset">Match reset timing</option><option value="instant">Instant</option><option value="smooth">Smooth · 750 ms</option>
        </select>
      </div>
      <div className={s.formGroup}><label className={s.label} htmlFor={id+'-preset'}>Depth slab preset</label>
        <select className={s.select} id={id+'-preset'} value={active===undefined?'none':slabWidths.includes(active)?active:'custom'} disabled={disabled}
          onChange={e=>{if(e.target.value==='full')restoreDepth();else slab(Number(e.target.value))}}>
          <option value="none" disabled>Choose thickness…</option>
          {active!==undefined&&<option value="full">Restore prior depth</option>}
          {active!==undefined&&!slabWidths.includes(active)&&<option value="custom" disabled>Custom depth</option>}
          {slabWidths.map(depth=><option key={depth} value={depth}>{depth} Å thick</option>)}
        </select>
      </div>
      <div className={s.formGroup}><label className={s.label} htmlFor={id+'-depth'}>Custom depth (Å)</label>
        <input className={s.input} id={id+'-depth'} type="number" min="0.2" max="2000" step="any" value={width}
          disabled={disabled} onChange={e=>setWidth(e.target.value)} onKeyDown={e=>{
            if(e.key==='Enter'){e.preventDefault();slab(Number(width))}
          }} />
      </div>
    </div>
    <p>Depth cuts in front of and behind the focus point without zooming. Camera fit and scene recall can replace the current clipping range.</p>
    <div className={css.sceneActions}>
      <button type="button" className={s.btnSecondary} disabled={disabled||!width.trim()}
        onClick={()=>slab(Number(width))}>Apply depth</button>
      <button type="button" className={s.btnSecondary} disabled={disabled||active===undefined} onClick={restoreDepth}>Restore prior depth</button>
      <p role="status" aria-label="Depth setting">{active===undefined?'No manual slab':`Depth slab: ${active} Å`}</p>
    </div>
    {error&&<p className={css.sceneError} role="alert">{error}</p>}
  </div>
}
