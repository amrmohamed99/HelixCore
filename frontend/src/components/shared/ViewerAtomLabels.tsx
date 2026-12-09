import { useEffect, useRef } from 'react'
import type { PluginContext } from 'molstar/lib/mol-plugin/context'
import type { Model } from 'molstar/lib/mol-model/structure'
import type { Vec3, Vec4 } from 'molstar/lib/mol-math/linear-algebra'
import css from './StructureViewer.module.css'

export type ViewerAtomLabel = {id: number; text: string; point: Vec3; model: Model}

export default function ViewerAtomLabels({ plugin, labels }: {plugin?: PluginContext; labels: ViewerAtomLabel[]}) {
  const nodes = useRef(new Map<number,HTMLSpanElement>())
  useEffect(() => {
    const canvas = plugin?.canvas3d
    if (!canvas || !labels.length) return
    const position = [0,0,0,0] as unknown as Vec4 // Mol* writes four numeric components into this tuple.
    const draw = () => {
      const viewport = canvas.camera.viewport
      const structures = plugin.managers.structure.hierarchy.current.structures
      for (const label of labels) {
        const node = nodes.current.get(label.id)
        if (!node) continue
        canvas.camera.project(position,label.point)
        const x = (position[0]-viewport.x)/viewport.width
        const y = 1-(position[1]-viewport.y)/viewport.height
        node.hidden = ![x,y,position[2]].every(n=>Number.isFinite(n)&&n>=0&&n<=1) ||
          !structures.some(({cell})=>cell.obj?.data.models.includes(label.model))
        if (!node.hidden) {
          node.style.left = `${100*x}%`
          node.style.top = `${100*y}%`
          node.style.translate = x > .65 ? 'calc(-100% - 8px) -100%' : '8px -100%'
        }
      }
    }
    draw()
    const subscription = canvas.didDraw.subscribe(draw)
    return () => subscription.unsubscribe()
  }, [plugin,labels])
  if (!labels.length) return null
  return <div className={css.atomLabelOverlay} aria-hidden="true">
    {labels.map(label=><span key={label.id} hidden ref={node=>{
      if (node) nodes.current.set(label.id,node); else nodes.current.delete(label.id)
    }}>{label.text}</span>)}
  </div>
}
