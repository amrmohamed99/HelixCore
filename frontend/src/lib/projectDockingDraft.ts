import type { AutoDockAnnealing, AutoDockSearch, Placement, ScoringProfile } from './portableProjects'

const SETTINGS = {
  seed: '42', exhaustiveness: '8', modes: '9', concurrency: '1', budget: '1',
  perPair: '1', mapSpacing: '0.375', energyRange: '3', searchRuns: '9',
  evaluations: '250000', population: '150',
}
const PATH = /^files\/[a-f0-9]{32}\.pdbqt$/
const KEY = 'helix:project-docking-draft:v1:'
const MAX_LENGTH = 2 * 1024 * 1024
const SCORES: ScoringProfile[] = ['vina', 'vinardo', 'ad4', 'autodock4', 'qvinaw']
const PLACEMENTS: Placement[] = ['manual', 'whole_receptor', 'residue']
const SEARCHES: AutoDockSearch[] = ['lga', 'ga', 'local', 'annealing']
const DEFAULT_ANNEALING = {
  cycles: '20', accepted_steps: '1000', rejected_steps: '1000', initial_rt_cal_per_mol: '100', cooling_factor: '0.95',
  translation_angstrom: '0.2', rotation_degrees: '5', torsion_degrees: '5',
  translation_factor: '1', rotation_factor: '1', torsion_factor: '1',
  max_initial_energy_kcal_mol: '0', max_attempts: '10000',
}
export type AnnealingDraft = typeof DEFAULT_ANNEALING & Pick<AutoDockAnnealing, 'schedule' | 'state_selection'>
  & { customizeInitialization: boolean }
export const emptyAnnealingDraft = (): AnnealingDraft =>
  ({ ...DEFAULT_ANNEALING, schedule: 'linear', state_selection: 'minimum', customizeInitialization: false })
export const changedAnnealingDraft = (draft: AnnealingDraft) => {
  const defaults = emptyAnnealingDraft()
  return (Object.keys(defaults) as (keyof AnnealingDraft)[]).some(key => draft[key] !== defaults[key])
}
export const annealingFields = [
  ['cycles', 'Cooling cycles', 1, 100, true],
  ['accepted_steps', 'Accepted steps per cycle', 1, 30000, true],
  ['rejected_steps', 'Rejected steps per cycle', 1, 30000, true],
  ['initial_rt_cal_per_mol', 'Initial RT (cal/mol)', 0.01, 10000],
  ['cooling_factor', 'Cooling factor per cycle', 0.01, 0.9999],
] as const
export const annealingMoveFields = [
  ['translation_angstrom', 'Translation step (Å)', 0.01, 10],
  ['rotation_degrees', 'Rotation step (°)', 0.01, 180],
  ['torsion_degrees', 'Torsion step (°)', 0.01, 180],
  ['translation_factor', 'Translation factor per cycle', 0.01, 1],
  ['rotation_factor', 'Rotation factor per cycle', 0.01, 1],
  ['torsion_factor', 'Torsion factor per cycle', 0.01, 1],
] as const
export const annealingInitializationFields = [
  ['max_initial_energy_kcal_mol', 'Initial energy target (kcal/mol)', 0, 1000],
  ['max_attempts', 'Maximum initialization attempts', 1, 10000, true],
] as const
export const customAnnealingMoves = (draft: AnnealingDraft) =>
  annealingMoveFields.some(([key]) => !validAnnealingNumber(draft[key], 0.01, Infinity) || Number(draft[key]) !== Number(DEFAULT_ANNEALING[key]))
export const validAnnealingNumber = (value: string, min: number, max: number, integer = false) => {
  const n = Number(value)
  return value.trim() !== '' && Number.isFinite(n) && n >= min && n <= max && (!integer || Number.isInteger(n))
}
export function annealingOptions(draft: AnnealingDraft): AutoDockAnnealing | null {
  const fields = [...annealingFields, ...annealingMoveFields,
    ...(draft.customizeInitialization ? annealingInitializationFields : [])]
  for (const [key, , min, max, integer] of fields) {
    if (key === 'cooling_factor' && draft.schedule === 'linear') continue
    if (!validAnnealingNumber(draft[key], min, max, integer)) return null
  }
  const values = {
    cycles: Number(draft.cycles), accepted_steps: Number(draft.accepted_steps),
    rejected_steps: Number(draft.rejected_steps), initial_rt_cal_per_mol: Number(draft.initial_rt_cal_per_mol),
    state_selection: draft.state_selection,
    ...(customAnnealingMoves(draft) ? {
      moves: {
        translation_angstrom: Number(draft.translation_angstrom), rotation_degrees: Number(draft.rotation_degrees),
        torsion_degrees: Number(draft.torsion_degrees), translation_factor: Number(draft.translation_factor),
        rotation_factor: Number(draft.rotation_factor), torsion_factor: Number(draft.torsion_factor),
      },
    } : {}),
    ...(draft.customizeInitialization ? {
      initialization: { max_initial_energy_kcal_mol: Number(draft.max_initial_energy_kcal_mol), max_attempts: Number(draft.max_attempts) },
    } : {}),
  }
  return draft.schedule === 'linear' ? { ...values, schedule: 'linear' }
    : { ...values, schedule: 'geometric', cooling_factor: Number(draft.cooling_factor) }
}

export type DockingDraft = {
  receptors: Record<string, string[]>
  placements: Record<string, Placement>
  ligands: string[]
  settings: typeof SETTINGS
  scoring: ScoringProfile
  search: AutoDockSearch
  annealing: AnnealingDraft
}

export const emptyDockingDraft = (): DockingDraft => ({
  receptors: {}, placements: {}, ligands: [], settings: { ...SETTINGS }, scoring: 'vina', search: 'lga',
  annealing: emptyAnnealingDraft(),
})

const dataObject = (value: unknown): Record<string, unknown> =>
  value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {}
const numericInput = (value: unknown): value is string =>
  typeof value === 'string' && value.length <= 64 && (value === '' || Number.isFinite(Number(value)))

function decodeDockingDraft(raw: string | null) {
  const draft = emptyDockingDraft()
  try {
    if (raw === null) return { draft, restored: false, error: false }
    if (raw.length > MAX_LENGTH) throw new Error('Draft size limit')
    const data = dataObject(JSON.parse(raw))
    if (data.version !== 1) throw new Error('Draft version')
    for (const [path, grid] of Object.entries(dataObject(data.receptors))) {
      if (PATH.test(path) && Array.isArray(grid) && grid.length === 6 && grid.every(numericInput)) draft.receptors[path] = grid
    }
    for (const [path, placement] of Object.entries(dataObject(data.placements))) {
      if (path in draft.receptors && PLACEMENTS.includes(placement as Placement)) draft.placements[path] = placement as Placement
    }
    if (Array.isArray(data.ligands)) draft.ligands = [...new Set(data.ligands.filter(
      (path): path is string => typeof path === 'string' && PATH.test(path),
    ))]
    const settings = dataObject(data.settings)
    for (const key of Object.keys(SETTINGS) as (keyof typeof SETTINGS)[]) {
      const value = settings[key]
      if (numericInput(value)) draft.settings[key] = value
    }
    if (SCORES.includes(data.scoring as ScoringProfile)) draft.scoring = data.scoring as ScoringProfile
    if (SEARCHES.includes(data.search as AutoDockSearch)) draft.search = data.search as AutoDockSearch
    const annealing = dataObject(data.annealing)
    for (const [key] of [...annealingFields, ...annealingMoveFields, ...annealingInitializationFields]) {
      const value = annealing[key]
      if (numericInput(value)) draft.annealing[key] = value
    }
    if (annealing.schedule === 'geometric') draft.annealing.schedule = 'geometric'
    if (annealing.state_selection === 'last') draft.annealing.state_selection = 'last'
    draft.annealing.customizeInitialization = annealing.customizeInitialization === true
    return { draft, restored: true, error: false }
  } catch {
    return { draft, restored: false, error: true }
  }
}

export function readDockingDraft(project: string) {
  try { return decodeDockingDraft(project ? localStorage.getItem(KEY + project) : null) }
  catch { return { draft: emptyDockingDraft(), restored: false, error: true } }
}

export async function loadProfileDockingDraft(project: string) {
  const bridge = globalThis.window?.electronAPI
  if (!project || !bridge?.readDockingDraft || !bridge.writeDockingDraft) return readDockingDraft(project)
  try {
    const stored = await bridge.readDockingDraft(project)
    if (stored !== undefined) return decodeDockingDraft(stored)
    const legacy = readDockingDraft(project)
    if (legacy.restored) {
      try { await bridge.writeDockingDraft(project, JSON.stringify({ ...legacy.draft, version: 1 })) }
      catch { return { ...legacy, error: true } }
    }
    return legacy
  } catch {
    return { draft: emptyDockingDraft(), restored: false, error: true }
  }
}

export async function saveProfileDockingDraft(project: string, draft: DockingDraft | null): Promise<boolean> {
  const bridge = globalThis.window?.electronAPI
  if (!project || !bridge?.writeDockingDraft) return writeDockingDraft(project, draft)
  try {
    const data = draft ? JSON.stringify({ ...draft, version: 1 }) : null
    if (data && data.length > MAX_LENGTH) return false
    await bridge.writeDockingDraft(project, data)
    // Retain compatibility with older builds, but never use this mirror as an acknowledgement.
    writeDockingDraft(project, draft)
    return true
  } catch { return false }
}

export function writeDockingDraft(project: string, draft: DockingDraft | null): boolean {
  if (!project) return true
  try {
    if (!draft) localStorage.removeItem(KEY + project)
    else {
      const data = JSON.stringify({ ...draft, version: 1 })
      if (data.length > MAX_LENGTH) return false
      localStorage.setItem(KEY + project, data)
    }
    return true
  } catch {
    return false
  }
}
