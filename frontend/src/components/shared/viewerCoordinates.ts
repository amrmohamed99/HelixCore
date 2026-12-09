import type { PluginContext } from 'molstar/lib/mol-plugin/context'
import type { Structure } from 'molstar/lib/mol-model/structure'

export type CoordinateContext =
  | { kind: 'structure-explorer'; source?: { label: string; format: string; sha256: string } }
  | { kind: 'project-pose'; run: string; pair: string; attempt: string; poseOrdinal: number;
    modelSerial: number; receptorVersion: string; ligandVersion: string }
export type CoordinateScope = 'represented' | 'selected'
export type CoordinateInput = { text: string; format: string }
export type SceneRecall = { id: number; name: string }

const categories = new Set(['atom_site', 'entity', 'struct_asym', 'entity_poly', 'entity_poly_seq', 'chem_comp'])
const encoder = new TextEncoder()
const maxAtoms = 250_000

async function sha256(bytes: Uint8Array<ArrayBuffer>) {
  const hash = await crypto.subtle.digest('SHA-256', bytes)
  return Array.from(new Uint8Array(hash), byte => byte.toString(16).padStart(2, '0')).join('')
}

export async function exportViewerCoordinates(
  plugin: PluginContext, scope: CoordinateScope, context: CoordinateContext,
  inputs: readonly (CoordinateInput | undefined)[], recall: SceneRecall | undefined, signal: AbortSignal,
) {
  const { Zip, to_mmCIF, StructureUniqueSubsetBuilder, Unit, OrderedSet } = await import('./molstarRuntime')
  signal.throwIfAborted()
  const frames = plugin.managers.structure.hierarchy.current.trajectories
  const represented = scope === 'represented'
  const rawLayers: { file: string; role: string; input: CoordinateInput; modelOrdinal: number;
    modelNumber: number; frameCount: number; count: number;
    operators: { name: string; matrix: number[] }[]; bytes: Uint8Array<ArrayBuffer> }[] = []
  let atomCount = 0
  for (const [index, frame] of frames.entries()) {
    const input = inputs[index]
    const model = frame.models[0]
    if (!input || !model?.cell.obj) throw new Error('The scene contains a layer whose source cannot be identified.')
    const views = model.structures.filter(view => (view.transform?.cell.obj ?? view.cell.obj)?.data)
    if (views.length !== 1) throw new Error('Coordinate export requires one structure per loaded layer.')
    const view = views[0]
    const root = (view.transform?.cell.obj ?? view.cell.obj)!.data
    if (represented && (view.cell.state.isHidden || view.transform?.cell.state.isHidden)) continue
    const builder = new StructureUniqueSubsetBuilder(root)
    function addStructureAtoms(unit: Structure['units'][number], elements: ArrayLike<number>) {
      if (!Unit.isAtomic(unit) || !elements.length) return
      for (let i = 0; i < elements.length; i++) {
        if (builder.has(unit.id, elements[i])) continue
        if (++atomCount > maxAtoms) throw new Error('This export exceeds 250,000 atoms. Select a smaller region.')
        builder.addToUnit(unit.id, elements[i])
      }
    }
    if (represented) {
      for (const component of view.components) {
        if (component.cell.state.isHidden || !component.representations.some(rep => rep.cell.obj && !rep.cell.state.isHidden)) continue
        for (const unit of component.cell.obj?.data.units ?? []) addStructureAtoms(unit, unit.elements)
      }
    } else {
      const loci = plugin.managers.structure.selection.getLoci(root)
      if (loci.kind === 'empty-loci') continue
      for (const { unit, indices } of loci.elements) {
        if (!Unit.isAtomic(unit)) continue
        const elements = Array.from({ length: OrderedSet.size(indices) }, (_, i) => unit.elements[OrderedSet.getAt(indices,i)])
        addStructureAtoms(unit, elements)
      }
    }
    if (builder.isEmpty) continue
    const subset = builder.getStructure()
    const operators = new Map<string, { name: string; matrix: number[] }>()
    for (const unit of subset.units) {
      const { name, matrix } = unit.conformation.operator
      const item = { name, matrix: Array.from(matrix) }
      operators.set(JSON.stringify(item), item)
    }
    const role = index === 0 ? 'primary' : index === 1 ? 'overlay' : `overlay-${index}`
    const text = to_mmCIF(role, subset, false, { includedCategoryNames: categories })
    if (typeof text !== 'string') throw new Error('The Viewer did not produce a text mmCIF.')
    rawLayers.push({ file: `${role}.cif`, role, input, modelOrdinal: Number(model.cell.params?.values.modelIndex ?? 0)+1,
      modelNumber: model.cell.obj.data.modelNum, frameCount: frame.cell.obj?.data.frameCount ?? 1,
      count: subset.elementCount, operators: [...operators.values()], bytes: encoder.encode(text) })
  }
  if (!rawLayers.length) throw new Error(represented ? 'No visible molecular components contain atoms to export.'
    : 'No atoms are selected. Select atoms before exporting.')
  const files: Record<string, Uint8Array<ArrayBuffer>> = {}
  const layers = await Promise.all(rawLayers.map(async ({ bytes, input, ...layer }) => {
    files[layer.file] = bytes
    const [outputSha256, viewerInputSha256] = await Promise.all([sha256(bytes), sha256(encoder.encode(input.text))])
    return { ...layer, outputSha256, viewerInputSha256, sourceFormat: input.format }
  }))
  const manifest = {
    schema: 'helix.scene-coordinates/1', scene: 'current live view', lastFullSceneRecall: recall ?? null, scope, context,
    format: 'text PDBx/mmCIF', coordinateUnit: 'angstrom', coordinateDecimalPlaces: 3,
    operatorMatrixConvention: 'column-major; source-to-scene transform already applied to exported coordinates',
    inputHashConvention: 'SHA-256 of the UTF-8 text supplied to the Viewer parser',
    limitations: [
      represented ? 'Includes atoms in components with visible representations; not a pixel, clipping, or hydrogen-visibility mask.'
        : 'Includes currently selected atomic coordinates; selection can extend outside visible representations.',
      'Coarse-grained geometry, density, measurements, edited-copy previews, and the camera are not exported.',
      'Coordinates only: this is not the raw pose or a converted complex; original connectivity, charges, and scoring metadata are not preserved.',
      'A recalled scene is provenance only; the exported coordinates come from the active view, not the saved snapshot.',
    ],
    layers,
  }
  files['manifest.json'] = encoder.encode(JSON.stringify(manifest, null, 2) + '\n')
  signal.throwIfAborted()
  const zip = await Zip(files, true).run()
  signal.throwIfAborted()
  return { zip, atomCount, layerCount: layers.length }
}
