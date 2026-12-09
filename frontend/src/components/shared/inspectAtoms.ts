import type { StructureElement as Elements, Unit as StructureUnit } from 'molstar/lib/mol-model/structure'
import type { UnitIndex } from 'molstar/lib/mol-model/structure/structure/element/util'

export type AtomLoci = Elements.Loci
export type Scope = 'atom' | 'residue' | 'chain' | 'segment' | 'molecule' | 'structure' | 'alpha'
export type Measure = 'distance' | 'angle' | 'dihedral'
export type SegmentIndex = Map<number, Map<number, string>>
export const requiredAtoms = {distance:2, angle:3, dihedral:4} as const
export const scopes: [Scope, string][] = [
  ['atom','Atom'], ['residue','Residue'], ['chain','Author chain'], ['segment','PDB segment'],
  ['molecule','Covalently connected molecule'], ['structure','Loaded structure'], ['alpha','Cα in residue'],
]

// Mol* does not preserve the legacy PDB segment field. Read only its fixed
// columns and identify records by the model ordinal and original atom serial.
export function readSegments(source: string, format: string): SegmentIndex {
  const result: SegmentIndex = new Map()
  if (format !== 'pdb') return result
  let model = 0
  for (const line of source.split(/\r?\n/)) {
    if (line.startsWith('MODEL ')) model += 1
    if (!line.startsWith('ATOM  ') && !line.startsWith('HETATM')) continue
    if (model === 0) model = 1
    if (!/^\d+$/.test(line.slice(6,11).trim())) continue
    const serial = Number(line.slice(6,11)), segment = line.slice(72,76).trim()
    const atoms = result.get(model) ?? new Map<number,string>()
    // Duplicate IDs are not safe to resolve; keep them unassigned.
    atoms.set(serial, atoms.has(serial) ? '' : segment)
    result.set(model, atoms)
  }
  return result
}

export type InspectionRuntime = Pick<typeof import('./molstarRuntime'), 'BondType' | 'OrderedSet' | 'StructureElement' | 'StructureProperties' | 'Unit' | 'Vec3'>

export function describeAtom(runtime: InspectionRuntime, location: Elements.Location) {
  const { atom, residue, chain } = runtime.StructureProperties
  const authorChain = chain.auth_asym_id(location).trim()
  const ins = residue.pdbx_PDB_ins_code(location).trim()
  return { id:atom.id(location), label:`${atom.auth_atom_id(location)} · ${residue.auth_comp_id(location)} ${residue.auth_seq_id(location)}${ins} · chain ${authorChain || '—'}` }
}

function connected(runtime: InspectionRuntime, atom: AtomLoci) {
  const {structure} = atom, {Unit, OrderedSet, BondType} = runtime
  const seed = atom.elements[0]
  const queue: [StructureUnit['id'], UnitIndex][] = [[seed.unit.id, OrderedSet.getAt(seed.indices,0)]]
  const seen = new Map<StructureUnit['id'], Set<UnitIndex>>()
  const add = (unit: StructureUnit['id'], index: UnitIndex) => {
    const indices = seen.get(unit) ?? new Set<UnitIndex>()
    if (indices.has(index)) return
    indices.add(index); seen.set(unit,indices); queue.push([unit,index])
  }
  seen.set(queue[0][0],new Set([queue[0][1]]))
  for (let i=0;i<queue.length;i++) {
    const [id,index] = queue[i], unit = structure.unitMap.get(id)
    if (!unit || !Unit.isAtomic(unit)) continue
    const { offset, b, edgeProps } = unit.bonds
    for (let edge=offset[index];edge<offset[index+1];edge++) if (BondType.isCovalent(edgeProps.flags[edge])) add(id,b[edge])
    const inter = structure.interUnitBonds
    for (const slot of inter.getEdgeIndices(index,id)) {
      const edge = inter.edges[slot]
      if (edge.unitA === id && edge.indexA === index && BondType.isCovalent(edge.props.flag)) add(edge.unitB,edge.indexB)
    }
  }
  return runtime.StructureElement.Loci(structure,[...seen].map(([id,indices]) => ({
    unit:structure.unitMap.get(id)!, indices:OrderedSet.ofSortedArray([...indices].sort((a,b)=>a-b)),
  })))
}

export function selectScope(runtime: InspectionRuntime, pick: AtomLoci, scope: Scope, segments?: SegmentIndex) {
  const { StructureElement, StructureProperties, Unit, OrderedSet } = runtime
  if (scope === 'atom') return pick
  if (scope === 'molecule') return connected(runtime,pick)
  const seed = StructureElement.Loci.getFirstLocation(pick)!
  const { atom, residue, chain, unit:unitProps } = StructureProperties
  const tag = segments?.get(seed.unit.model.modelNum)?.get(atom.id(seed))
  if (scope === 'segment' && !tag) throw new Error('This atom has no unambiguous PDB segment ID.')
  const authorChain = chain.auth_asym_id(seed), residueIndex = residue.key(seed)
  const operator = unitProps.instance_id(seed)
  const entries: AtomLoci['elements'][number][] = []
  const loc = StructureElement.Location.create(pick.structure)
  for (const unit of pick.structure.units) {
    if (!Unit.isAtomic(unit) || unit.model.id !== seed.unit.model.id) continue
    loc.unit = unit
    if (scope !== 'structure' && unitProps.instance_id(loc) !== operator) continue
    const indices: UnitIndex[] = []
    for (let i=0;i<unit.elements.length;i++) {
      loc.element = unit.elements[i]
      const sameResidue = residue.key(loc) === residueIndex
      if (scope === 'structure' || (scope === 'chain' && chain.auth_asym_id(loc) === authorChain) ||
          (scope === 'segment' && segments?.get(unit.model.modelNum)?.get(atom.id(loc)) === tag) ||
          (scope === 'residue' && sameResidue) ||
          (scope === 'alpha' && sameResidue && atom.label_atom_id(loc) === 'CA' && atom.type_symbol(loc) === 'C')) {
        indices.push(i as UnitIndex)
      }
    }
    if (indices.length) entries.push({unit,indices:OrderedSet.ofSortedArray(indices)})
  }
  if (!entries.length) throw new Error('No atoms match this scope.')
  return StructureElement.Loci(pick.structure,entries)
}

export function geometry(runtime: InspectionRuntime, atoms: AtomLoci[], type: Measure) {
  const { Vec3, StructureElement } = runtime
  const points = atoms.map(atom => {
    const {unit,element} = StructureElement.Loci.getFirstLocation(atom)!
    return unit.conformation.position(element,Vec3())
  })
  const [a,b,c,d] = points
  if (type === 'distance') return Vec3.distance(a,b)
  const ab = Vec3.sub(Vec3(),a,b), cb = Vec3.sub(Vec3(),c,b)
  if (Vec3.magnitude(ab) < 1e-8 || Vec3.magnitude(cb) < 1e-8) throw new Error('Pick atoms at distinct positions for this measurement.')
  if (type === 'angle') return Vec3.angle(ab,cb)*180/Math.PI
  const dc = Vec3.sub(Vec3(),d,c)
  if (Vec3.magnitude(Vec3.cross(Vec3(),ab,cb)) < 1e-8 || Vec3.magnitude(Vec3.cross(Vec3(),cb,dc)) < 1e-8)
    throw new Error('A dihedral is undefined for these collinear atoms.')
  return Vec3.dihedralAngle(a,b,c,d)*180/Math.PI
}
