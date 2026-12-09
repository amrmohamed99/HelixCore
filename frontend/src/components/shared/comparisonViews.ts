import type { Camera } from 'molstar/lib/mol-canvas3d/camera'
import type { Canvas3D } from 'molstar/lib/mol-canvas3d/canvas3d'
import type { PluginContext } from 'molstar/lib/mol-plugin/context'
import type { State } from 'molstar/lib/mol-state'

export type ComparisonMode = 'layers' | 'models' | 'layer-models'
export type ComparisonLayer = { name: string; trajectory: string; model: string; count: number }
export type ComparisonTile = { title: string; layers: string[]; missing: string[]; snapshot?: State.Snapshot }
export type Comparison = {
  tiles: ComparisonTile[]
  camera: Camera.Snapshot
  display: Pick<Canvas3D['props'], 'camera' | 'cameraFog' | 'renderer' | 'postprocessing'>
}

export function comparisonLayers(plugin: PluginContext): ComparisonLayer[] {
  return plugin.managers.structure.hierarchy.current.trajectories.flatMap((trajectory,i) => {
    const model = trajectory.models[0]
    if (!model || !model.structures.some(structure => structure.components.some(component => component.representations.length))) return []
    return [{name: i===0 ? 'Primary structure' : i===1 ? 'Overlay' : `Overlay ${i}`,
      trajectory: trajectory.cell.transform.ref, model: model.cell.transform.ref, count: trajectory.cell.obj?.data.frameCount ?? 1}]
  })
}

export function makeComparison(
  plugin: PluginContext, mode: ComparisonMode, a: number, b: number,
): Comparison {
  const canvas = plugin.canvas3d
  const layers = comparisonLayers(plugin).slice(0,2)
  const count = Math.max(1, ...layers.map(layer=>layer.count))
  if (!canvas || !layers.length) throw new Error('Choose a visible molecular representation before comparing views.')
  if (mode === 'layers' && layers.length < 2) throw new Error('Add an overlay to compare layers.')
  if (mode !== 'layers' && (!Number.isInteger(a) || !Number.isInteger(b) || a === b || a < 1 || b < 1 || a > count || b > count))
    throw new Error('Choose two different coordinate models.')
  if (mode === 'layers' && (!Number.isInteger(a) || a < 0 || a > count))
    throw new Error('Choose an available coordinate model.')

  // Only clone coordinate branches. Annotations, measurement objects and
  // density branches are not part of a coordinate-model comparison.
  const source = plugin.state.data.getSnapshot()
  const branchByRef = new Map<string,string>()
  const trajectoryRefs = new Set(layers.map(layer=>layer.trajectory))
  for (const transform of source.tree.transforms) {
    const branch = trajectoryRefs.has(transform.ref) ? transform.ref : branchByRef.get(transform.parent)
    if (branch) branchByRef.set(transform.ref,branch)
  }
  const build = (title:string, requested:ComparisonLayer[], index:number):ComparisonTile => {
    const visible = requested.filter(layer=>layer.count>=index)
    const missing = requested.filter(layer=>layer.count<index).map(layer=>layer.name)
    if (!visible.length) return {title,layers:[],missing}
    const roots = new Set(visible.map(layer=>layer.trajectory))
    const refs = new Set<string>()
    for (const layer of visible) {
      let ref = layer.trajectory
      while (!refs.has(ref)) {
        refs.add(ref)
        const parent = plugin.state.data.tree.transforms.get(ref)?.parent
        if (!parent || parent === ref) break
        ref = parent
      }
    }
    const byModel = new Set(visible.map(layer=>layer.model))
    const transforms = source.tree.transforms.flatMap(transform => {
      const branch = branchByRef.get(transform.ref)
      if (!refs.has(transform.ref) && (!branch || !roots.has(branch))) return []
      const clone = structuredClone(transform)
      // Visibility can change at runtime without rewriting the transform.
      clone.state = { ...clone.state, isHidden: plugin.state.data.cells.get(clone.ref)?.state.isHidden }
      if (index && byModel.has(clone.ref)) clone.params = {...clone.params as object,modelIndex:index-1}
      return [clone]
    })
    return {title,layers:visible.map(layer=>layer.name),missing,snapshot:{tree:{transforms}}}
  }
  // Structure Explorer exposes one primary and one overlay. Bound GPU use
  // to at most four temporary canvases (two layers × two chosen models).
  const tiles = mode === 'layers' ? layers.map(layer=>build(layer.name,[layer],a))
    : [a,b].flatMap(index=>mode==='models' ? [build(`Model ${index}`,layers,index)]
      : layers.map(layer=>build(`${layer.name} · Model ${index}`,[layer],index)))
  const {camera,cameraFog,renderer,postprocessing} = canvas.props
  return {tiles,camera:canvas.camera.getSnapshot(),display:structuredClone({camera,cameraFog,renderer,postprocessing})}
}

export async function mountComparisonTile(
  host: HTMLDivElement, comparison: Comparison, snapshot: State.Snapshot, signal: AbortSignal,
) {
  const {PluginContext,DefaultPluginSpec} = await import('./molstarRuntime')
  signal.throwIfAborted()
  const plugin = new PluginContext(DefaultPluginSpec())
  try {
    await plugin.init()
    signal.throwIfAborted()
    if (!await plugin.mountAsync(host) || !plugin.canvas3d) throw new Error('Could not start this comparison canvas.')
    signal.throwIfAborted()
    await plugin.runTask(plugin.state.data.setSnapshot(snapshot))
    signal.throwIfAborted()
    const canvas = plugin.canvas3d
    plugin.animationLoop.stop()
    canvas.setProps({...comparison.display, cameraResetDurationMs:0,
      camera: {...comparison.display.camera, helper:{axes:{name:'off',params:{}}}}})
    canvas.commit(true)
    const sphere = canvas.boundingSphereVisible
    if (!sphere || !Number.isFinite(sphere.radius) || sphere.radius <= 0) throw new Error('No visible geometry in this view.')
    return {plugin,sphere}
  } catch (error) {
    plugin.dispose()
    throw error
  }
}

export type ComparisonCanvas = Awaited<ReturnType<typeof mountComparisonTile>>
export async function fitComparison(tiles: readonly ComparisonCanvas[], {camera}:Comparison) {
  if (!tiles.length) return
  const {Vec3,now} = await import('./molstarRuntime')
  const min = Vec3.create(Infinity,Infinity,Infinity), max = Vec3.create(-Infinity,-Infinity,-Infinity)
  for (const {sphere:{center,radius}} of tiles) {
    for(let i=0;i<3;i++){
      min[i]=Math.min(min[i],center[i]-radius)
      max[i]=Math.max(max[i],center[i]+radius)
    }
  }
  const center = Vec3.scale(Vec3(),Vec3.add(Vec3(),min,max),.5)
  const radius = Math.max(1,...tiles.map(({sphere})=>Vec3.distance(center,sphere.center)+sphere.radius))*1.12
  const direction = Vec3.sub(Vec3(),camera.target,camera.position)
  for (const {plugin} of tiles) {
    const canvas = plugin.canvas3d
    if (!canvas) continue
    canvas.tick(now(),{isSynchronous:true,manualDraw:true})
    const focus = canvas.camera.getInvariantFocus(center,radius,camera.up,direction)
    canvas.camera.setState({...focus,radiusMax:Math.max(1,radius*2)},0)
    canvas.requestDraw()
    // Previews are read-only: draw on demand instead of running four idle loops.
    canvas.tick(now(),{isSynchronous:true})
  }
}
