import type { Structure, StructureElement, Unit } from 'molstar/lib/mol-model/structure'
import type { AtomLoci } from './inspectAtoms'

export type SequenceRuntime = Pick<typeof import('./molstarRuntime'),
  'StructureElement' | 'StructureProperties' | 'OrderedSet' | 'Unit' |
  'isPolymer' | 'getProteinOneLetterCode' | 'getRnaOneLetterCode' | 'getDnaOneLetterCode'>
export type SequenceAtom = { key: string; name: string; id: number; unit: Unit.Atomic; index: StructureElement.UnitIndex }
export type SequenceResidue = { key: number; name: string; code: string; number: number; insertion: string; atoms: SequenceAtom[] }
export type SequenceChain = { key: string; name: string; instance: string; residues: SequenceResidue[] }
export type GapMode = 'hide' | 'compact' | 'all'
export const residueNumber = (residue: SequenceResidue) => `${residue.number}${residue.insertion}`

export function buildViewerChains(api: SequenceRuntime, structure: Structure): SequenceChain[] {
  const { StructureElement, StructureProperties: prop, Unit } = api
  const loc = StructureElement.Location.create(structure)
  const chains = new Map<string,{chain:SequenceChain; residues:Map<number,SequenceResidue>}>()
  for (const unit of structure.units) {
    if (!Unit.isAtomic(unit)) continue
    loc.unit = unit
    for (let index=0; index<unit.elements.length; index++) {
      loc.element = unit.elements[index]
      const residueKey = prop.residue.key(loc)
      if (prop.entity.type(loc) !== 'polymer' && !api.isPolymer(unit.model.atomicHierarchy.derived.residue.moleculeType[residueKey])) continue
      const key = JSON.stringify([unit.model.id,prop.chain.key(loc),prop.unit.instance_id(loc)])
      let entry = chains.get(key)
      if (!entry) {
        entry = {chain:{key,name:prop.chain.auth_asym_id(loc).trim() || 'Unlabeled',
          instance:prop.unit.operator_name(loc), residues:[]},residues:new Map()}
        chains.set(key,entry)
      }
      let residue = entry.residues.get(residueKey)
      if (!residue) {
        const name = prop.residue.auth_comp_id(loc)
        const comp = prop.residue.label_comp_id(loc)
        const codes = [api.getProteinOneLetterCode(comp),api.getRnaOneLetterCode(comp),api.getDnaOneLetterCode(comp)]
        residue = {key:residueKey,name,code:codes.find(code=>code!=='X') ?? 'X',number:prop.residue.auth_seq_id(loc),
          insertion:prop.residue.pdbx_PDB_ins_code(loc).trim(), atoms:[]}
        entry.residues.set(residueKey,residue)
        entry.chain.residues.push(residue)
      }
      const alt = prop.atom.label_alt_id(loc).trim()
      const name = prop.atom.auth_atom_id(loc)
      residue.atoms.push({key:`${unit.id}:${index}`,name:alt?`${name} · ${alt}`:name,
        id:prop.atom.id(loc),unit,index:index as StructureElement.UnitIndex})
    }
  }
  return [...chains.values()].map(({chain})=>chain)
}

export function sequenceLoci(api: SequenceRuntime, structure: Structure, atoms: readonly SequenceAtom[]) {
  const groups = new Map<Unit.Atomic,StructureElement.UnitIndex[]>()
  for (const atom of atoms) {
    const indices = groups.get(atom.unit)
    if (indices) indices.push(atom.index)
    else groups.set(atom.unit,[atom.index])
  }
  return api.StructureElement.Loci(structure,[...groups].map(([unit,indices])=>({
    unit,indices:api.OrderedSet.ofSortedArray(indices.sort((a,b)=>a-b)),
  }))) as AtomLoci
}

// Author numbering is not a chemical sequence alignment. Do not infer identities.
export function numberingGaps(previous: SequenceResidue | undefined, current: SequenceResidue, mode: GapMode) {
  if (!previous || mode === 'hide') return []
  const count = current.number - previous.number - 1
  if (!Number.isSafeInteger(count) || count < 1) return []
  if (mode === 'compact' || count > 24) return [{label:`–${count}`,description:`${count} skipped author numbers`}]
  return Array.from({length:count},(_,i)=>({label:'–',description:`Author number ${previous.number+1+i} not present`}))
}
