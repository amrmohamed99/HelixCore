import { useEffect, useRef, useState } from 'react'
import type { PointerEvent } from 'react'
import type { Canvas3D } from 'molstar/lib/mol-canvas3d/canvas3d'
import { Vec3 } from 'molstar/lib/mol-math/linear-algebra/3d/vec3'
import { Vec4 } from 'molstar/lib/mol-math/linear-algebra/3d/vec4'
import type { EditableAtom, Point3 } from './editPdbCopy'
import { moveAtDistance, pointDistance } from './editPdbCopy'
import css from './StructureViewer.module.css'

type Screen = [number,number,number]
type Drag = {id:number; x:number; y:number; start:Screen; anchor:Screen; moved:Point3}

export default function CopyAtomDrag({canvas,anchor,movable,length,locked,onCommit}: {
  canvas:Canvas3D; anchor:EditableAtom; movable:EditableAtom; length:number; locked:boolean; onCommit:(point:Point3)=>void
}) {
  const svg = useRef<SVGSVGElement>(null)
  const drag = useRef<Drag | null>(null)
  const [projected,setProjected] = useState<{anchor:Screen;movable:Screen} | null>(null)
  const [live,setLive] = useState<{anchor:Screen;movable:Screen;distance:number} | null>(null)
  function toScreen(point:Point3):Screen {
    const camera = canvas.camera, viewport = camera.viewport
    const result = Vec4()
    camera.project(result,Vec3.create(...point))
    return [(result[0]-viewport.x)/viewport.width,1-(result[1]-viewport.y)/viewport.height,result[2]]
  }

  useEffect(()=>{
    const refresh=()=>{if(!drag.current)setProjected({anchor:toScreen(anchor.point),movable:toScreen(movable.point)})}
    const state = canvas.camera.stateChanged.subscribe(refresh), resize = canvas.resized.subscribe(refresh)
    refresh()
    return ()=>{state.unsubscribe();resize.unsubscribe()}
  // Projection reads the current camera/viewport, rather than a saved snapshot.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  },[canvas,anchor,movable])

  function update(event:PointerEvent<SVGSVGElement>) {
    const active = drag.current, bounds = svg.current?.getBoundingClientRect()
    if (!active || active.id!==event.pointerId || !bounds?.width || !bounds.height) return
    const [u,v,z] = active.start, camera=canvas.camera, viewport=camera.viewport
    const x = u+(event.clientX-active.x)/bounds.width, y = v+(event.clientY-active.y)/bounds.height
    const out = Vec3()
    camera.unproject(out,Vec3.create(viewport.x+x*viewport.width,viewport.y+(1-y)*viewport.height,z))
    active.moved = moveAtDistance(anchor.point,[out[0],out[1],out[2]],movable.point,locked?length:undefined)
    setLive({anchor:active.anchor,movable:toScreen(active.moved),distance:pointDistance(anchor.point,active.moved)})
  }

  const pair = live ?? projected
  const visible = pair && [pair.anchor,pair.movable].every(([x,y,z])=>[x,y,z].every(Number.isFinite)&&x>=0&&x<=1&&y>=0&&y<=1&&z>=0&&z<=1)
  if (!visible || !pair) return null
  const percent=(value:number)=>`${value*100}%`
  return <svg ref={svg} className={css.atomDragOverlay} aria-label="Atom movement preview" onPointerMove={update}
    onPointerUp={event=>{
      const active=drag.current
      if(!active||active.id!==event.pointerId)return
      update(event);drag.current=null;setLive(null)
      if(pointDistance(active.moved,movable.point)>.001)onCommit(active.moved)
    }} onPointerCancel={()=>{drag.current=null;setLive(null)}} onLostPointerCapture={()=>{drag.current=null;setLive(null)}}>
    <line className={css.atomGuide} x1={percent(pair.anchor[0])} y1={percent(pair.anchor[1])} x2={percent(pair.movable[0])} y2={percent(pair.movable[1])} />
    <circle className={css.atomAnchor} cx={percent(pair.anchor[0])} cy={percent(pair.anchor[1])} r="6" />
    <circle className={css.atomHandle} aria-label={`Drag atom ${movable.serial}`} cx={percent(pair.movable[0])} cy={percent(pair.movable[1])} r="12"
      onPointerDown={event=>{
        if(event.button!==0||!projected||!svg.current)return
        event.preventDefault();event.stopPropagation()
        drag.current={id:event.pointerId,x:event.clientX,y:event.clientY,start:projected.movable,anchor:projected.anchor,moved:movable.point}
        svg.current.setPointerCapture(event.pointerId)
      }} />
    {live&&<text className={css.atomDragText} x={percent(pair.movable[0])} y={percent(pair.movable[1])} dy="-19" textAnchor="middle" data-distance={live.distance}>{live.distance.toFixed(3)} Å</text>}
  </svg>
}
