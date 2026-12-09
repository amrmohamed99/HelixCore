import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import type { Canvas3D } from 'molstar/lib/mol-canvas3d/canvas3d'
import StructureViewer from '@/components/shared/StructureViewer'
import type { ProjectGridGeometry } from '@/lib/projectGridGeometry'
import s from '@/styles/shared.module.css'
import p from './ProjectRun.module.css'

type Appearance = { geometry: ProjectGridGeometry | null; color: string; opacity: number }

export default function ProjectGridCanvas({ source, geometry, color, opacity }: Appearance & { source: string }) {
  const shell = useRef<HTMLDivElement>(null)
  const [canvas, setCanvas] = useState<Canvas3D | null>(null)
  const [overlay, setOverlay] = useState<'loading' | 'ready' | 'error'>('loading')
  const latest = useRef<Appearance>({ geometry, color, opacity })
  const update = useRef<(() => void) | null>(null)
  useLayoutEffect(() => {
    latest.current = { geometry, color, opacity }
    update.current?.()
  }, [geometry, color, opacity])

  useEffect(() => {
    if (!canvas) return
    let active = true
    let refresh = () => {}
    let dispose = () => {}
    const observer = new MutationObserver(() => refresh())
    void import('@/components/shared/molstarRuntime').then(({ Box, BoxCage, Color, Lines, LinesBuilder, Mat4, Mesh, MeshBuilder, Shape, ShapeRepresentation, Vec3 }) => {
      if (!active) return
      type ShapeData = { geometry: ProjectGridGeometry; color: ReturnType<typeof Color> }
      const transform = ({ center, size }: ProjectGridGeometry) =>
        Mat4.setTranslation(Mat4.fromScaling(Mat4(), Vec3.create(...size)), Vec3.create(...center))
      const outline = ShapeRepresentation((_, data: ShapeData, __, shape) => {
        const builder = LinesBuilder.create(12, 12, shape?.geometry)
        builder.addCage(transform(data.geometry), BoxCage(), 0)
        return Shape.create('Docking box outline', data, builder.getLines(), () => data.color, () => 2, () => 'Docking box')
      }, Lines.Utils)
      const fill = ShapeRepresentation((_, data: ShapeData, __, shape) => {
        const builder = MeshBuilder.createState(24, 12, shape?.geometry)
        builder.currentGroup = 0
        MeshBuilder.addPrimitive(builder, transform(data.geometry), Box())
        return Shape.create('Docking box fill', data, MeshBuilder.getMesh(builder), () => data.color, () => 1, () => 'Docking box')
      }, Mesh.Utils)
      let present = false
      let version = 0
      let queue = Promise.resolve()
      const remove = () => {
        if (!present) return
        canvas.remove(outline)
        canvas.remove(fill)
        present = false
      }
      const readToken = (token: string, fallback: string) => {
        const value = shell.current && getComputedStyle(shell.current).getPropertyValue(token).trim()
        return Color.fromHexStyle(value && /^#[0-9a-f]{6}$/i.test(value) ? value : fallback)
      }
      refresh = () => {
        const request = ++version
        queue = queue.then(async () => {
          if (!active || request !== version) return
          const { geometry, color, opacity } = latest.current
          canvas.setProps({ renderer: { backgroundColor: readToken('--bg-input', '#151821') } })
          if (!geometry) {
            remove()
            canvas.requestDraw()
            setOverlay('ready')
            return
          }
          const data = { geometry, color: readToken(`--${color}`, '#3385ff') }
          await outline.createOrUpdate({ lineSizeAttenuation: false }, data).run()
          if (!active) return
          await fill.createOrUpdate({ alpha: opacity, doubleSided: true, ignoreLight: true }, data).run()
          if (!active || request !== version) return
          outline.setState({ pickable: false })
          fill.setState({ pickable: false, visible: opacity > 0 })
          if (!present) {
            canvas.add(outline)
            canvas.add(fill)
            present = true
          }
          canvas.syncVisibility()
          canvas.requestDraw()
          setOverlay('ready')
        }).catch(() => { if (active) { remove(); canvas.requestDraw(); setOverlay('error') } })
      }
      dispose = () => { remove(); outline.destroy(); fill.destroy() }
      update.current = refresh
      observer.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] })
      refresh()
    }).catch(() => { if (active) setOverlay('error') })
    return () => {
      active = false
      observer.disconnect()
      update.current = null
      dispose()
    }
  }, [canvas])

  return <div ref={shell} className={p.section} role="region" aria-label="3D receptor and docking box">
    <div className={p.actions}>
      <button type="button" className={s.btnSecondary} disabled={!canvas || !geometry || overlay !== 'ready'} onClick={async () => {
        if (!canvas || !geometry) return
        const { Vec3 } = await import('@/components/shared/molstarRuntime')
        if (!shell.current) return
        const { center, size } = geometry
        const radius = Math.hypot(...size) * 0.60
        const focus = canvas.camera.getFocus(Vec3.create(...center), radius, Vec3.create(0, 1, 0), Vec3.create(0.45, 0.3, 1))
        canvas.camera.setState({ ...focus, radiusMax: Math.max(canvas.camera.state.radiusMax, radius * 2) }, 0)
        canvas.requestDraw()
      }}>Fit View to Box</button>
      <p className={p.muted}>Drag to rotate. Use the Viewer toolbar to rotate or reset the camera from the keyboard.</p>
    </div>
    <StructureViewer data={source} format="pdbqt" height={360} allowFullscreen={false} withViewerStyles onPreviewCanvas={setCanvas} />
    {canvas && overlay === 'loading' && <p className={p.muted} role="status">Preparing the docking box overlay…</p>}
    {overlay === 'error' && <p className={p.muted} role="alert">The 3D overlay could not be drawn. You can still use the orthogonal views and numeric grid.</p>}
  </div>
}
