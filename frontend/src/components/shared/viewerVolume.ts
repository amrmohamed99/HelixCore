import type { PluginContext } from 'molstar/lib/mol-plugin/context'
import type { Volume } from 'molstar/lib/mol-model/volume'
import type { Color } from 'molstar/lib/mol-util/color'
import { inspectLocalMap, measureDensity } from './densityMap'
import type { DensityRecord } from './ViewerDensityMap'

export type DensityLayer = { root: string; volume: Volume; visual?: string; volumeRef: string; record: DensityRecord }

export async function setDensityContour(plugin: PluginContext, layer: DensityLayer, raw: number | null) {
  const builder = plugin.state.data.build()
  if (raw == null || raw <= layer.record.min || raw >= layer.record.max) {
    if (layer.visual) {
      await builder.delete(layer.visual).commit({ revertOnError:true })
      layer.visual = undefined
    }
    return
  }
  const { createVolumeRepresentationParams, VolumeRepresentation3D } = await import('./molstarRuntime')
  const params = createVolumeRepresentationParams(plugin, layer.volume, {
    type:'isosurface', typeParams:{ isoValue:{kind:'absolute',absoluteValue:raw}, alpha:.60, tryUseGpu:false },
    color:'uniform', colorParams:{value:0x2283d6 as Color},
  })
  const ref = layer.visual
  if (ref) builder.to(ref).update(params)
  else {
    const visual = builder.to(layer.volumeRef).apply(VolumeRepresentation3D, params)
    await builder.commit({ revertOnError:true })
    if (!visual.selector.isOk) throw new Error('The renderer could not create this contour.')
    layer.visual = visual.ref
    return
  }
  await builder.commit({ revertOnError:true })
}

export async function loadDensityLayer(plugin: PluginContext, file: File) {
  const {buffer,format,count} = inspectLocalMap(file.name, await file.arrayBuffer())
  const provider = plugin.dataFormats.get('ccp4')
  if (!provider) throw new Error('The built-in CCP4 reader is unavailable.')
  const root = await plugin.builders.data.rawData({data:buffer,label:file.name})
  try {
    const { volume } = await provider.parse(plugin,root)
    if (!volume?.isOk || !volume.data || volume.data.grid.cells.data.length !== count)
      throw new Error('The density map could not be decoded.')
    const grid: Volume = volume.data
    const stats = measureDensity(grid.grid.cells.data)
    const record = {name:file.name, format, count, ...stats, rawLevel:stats.mean}
    const layer: DensityLayer = {root:root.ref, volume:grid, volumeRef:volume.ref, record}
    await setDensityContour(plugin,layer,record.rawLevel)
    return layer
  } catch (err) {
    await plugin.state.data.build().delete(root.ref).commit()
    throw err
  }
}
