export type HydrogenPolicy = 'keep' | 'remove'
export type Point3 = [number,number,number]
export type EditableAtom = { serial: number; hydrogen: boolean; label: string; point: Point3 }
const atomRecord = (line: string) => /^(ATOM  |HETATM)/.test(line)
const atomAssociation = (line: string) => /^(ANISOU|SIGATM|SIGUIJ)/.test(line)

function decimalSerial(field: string) {
  if (!/^\d{1,5}$/.test(field.trim())) throw new Error('This editor requires unique decimal PDB atom serials.')
  const serial = Number(field)
  if (!serial) throw new Error('This editor requires positive PDB atom serials.')
  return serial
}

function readAtoms(lines: string[]) {
  const atoms = new Map<number,EditableAtom>()
  for (const line of lines) {
    if (!atomRecord(line)) continue
    const serial = decimalSerial(line.slice(6,11))
    if (atoms.has(serial)) throw new Error(`Atom serial ${serial} occurs more than once.`)
    const element = line.slice(76,78).trim().toUpperCase()
    if (!/^[A-Z]{1,2}$/.test(element)) throw new Error(`Atom #${serial} is missing a valid PDB element field.`)
    const xyz = [line.slice(30,38),line.slice(38,46),line.slice(46,54)]
    if (xyz.some(value=>!value.trim() || !Number.isFinite(Number(value)))) throw new Error(`Atom #${serial} has invalid coordinates.`)
    atoms.set(serial,{serial,hydrogen:element==='H'||element==='D'||element==='T',
      label:`#${serial} · ${line.slice(12,16).trim()} · ${line.slice(17,27).trim()}`,point:xyz.map(Number) as Point3})
  }
  if (!atoms.size) throw new Error('This file has no PDB atom records to edit.')
  return atoms
}

export function editPdbCopy(source: string, hydrogenPolicy: HydrogenPolicy) {
  if (source.length > 8 * 1024 * 1024) throw new Error('This editor accepts PDB files up to 8 MB.')
  const newline = source.includes('\r\n') ? '\r\n' : '\n'
  const lines = source.split(/\r?\n/)
  if (lines.filter(line=>line.startsWith('MODEL ')).length > 1) throw new Error('Load a single-model PDB to edit a copy.')
  const atoms = readAtoms(lines)
  const hydrogen = [...atoms.values()].filter(atom=>atom.hydrogen).map(atom=>atom.serial)
  const removed = new Set(hydrogenPolicy==='remove'?hydrogen:[])
  if (removed.size === atoms.size) throw new Error('Removing hydrogen would leave the structure empty.')
  if (!removed.size) return {pdb:source, heavyAtoms:atoms.size-hydrogen.length, originalHydrogen:hydrogen.length,
    outputHydrogen:hydrogen.length, removed:[] as number[], trimmedBonds:0, atoms:[...atoms.values()]}
  let trimmedBonds = 0
  const output = lines.flatMap(line => {
    if (atomRecord(line) || atomAssociation(line)) return removed.has(decimalSerial(line.slice(6,11))) ? [] : [line]
    if (line.startsWith('MASTER')) return [] // record totals no longer describe this edited copy
    if (!line.startsWith('CONECT')) return [line]
    const head = decimalSerial(line.slice(6,11))
    const links = line.slice(11).match(/.{1,5}/g)?.filter(value=>value.trim()) ?? []
    if (removed.has(head)) {trimmedBonds+=links.length;return []}
    const keep = links.filter(value=>!removed.has(decimalSerial(value)))
    trimmedBonds += links.length-keep.length
    return keep.length ? [line.slice(0,11)+keep.join('')] : []
  }).join(newline)
  return {pdb:output,heavyAtoms:atoms.size-hydrogen.length,originalHydrogen:hydrogen.length,outputHydrogen:0,
    removed:[...removed],trimmedBonds,atoms:[...atoms.values()].filter(atom=>!removed.has(atom.serial))}
}

export function pointDistance(a:Point3,b:Point3) { return Math.hypot(a[0]-b[0],a[1]-b[1],a[2]-b[2]) }

export function moveAtDistance(anchor:Point3, proposed:Point3, original:Point3, target?:number):Point3 {
  if (!Number.isFinite(pointDistance(original,proposed))) throw new Error('The drag produced invalid coordinates.')
  if (target === undefined) return proposed
  const length = pointDistance(anchor,proposed)
  if (length < 1e-6) return original
  return anchor.map((value,i)=>value+(proposed[i]-value)*target/length) as Point3
}

export function writeAtomMove(pdb:string,serial:number,point:Point3) {
  const fields = point.map(value=>Math.abs(value)<.0005?'0.000':value.toFixed(3))
  if (point.some(value=>!Number.isFinite(value)) || fields.some(value=>value.length>8)) throw new Error('The proposed move exceeds PDB coordinate limits.')
  const lines = pdb.split(/(\r?\n)/)
  const index = lines.findIndex(line=>atomRecord(line)&&decimalSerial(line.slice(6,11))===serial)
  if (index<0) throw new Error('The selected atom is no longer in the copy.')
  const line = lines[index]
  lines[index] = line.slice(0,30)+fields.map(value=>value.padStart(8)).join('')+line.slice(54)
  return {pdb:lines.join(''),point:fields.map(Number) as Point3}
}
