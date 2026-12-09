import { downloadFile } from './export'
import type { PDBAnalysis, PrepareReceptorRequest, PrepareReceptorResponse, ProteinIntegrityComparison } from '@/types/api'

export type StructureRole = 'receptor' | 'ligand'
export type LibraryProvider = 'rcsb' | 'pubchem' | 'chembl'
export const PROVIDER_NAMES: Record<LibraryProvider, string> = { rcsb: 'RCSB PDB', pubchem: 'PubChem', chembl: 'ChEMBL' }
export const PROVIDER_COORDINATES = { archive: 'archive coordinates', 'provider-3d': 'downloaded 3D', 'provider-2d': 'downloaded 2D' }
export interface LibraryDescriptors {
  rdkit_version: string
  molecular_weight_da: number
  logp: number
  tpsa_angstrom2: number
  donors: number
  acceptors: number
  rotatable_bonds: number
}
export type LigandFlexibilityProfile = {
  flexible_amides: boolean
  rigid_macrocycles: boolean
  ring_cut: [number, number] | null
  locked_torsion: { smarts: string; pair: [number, number] } | null
}
export interface LibraryLigandPreparation {
  source_path: string
  prepared_path: string
  conformer_path: string
  coordinate_mode: 'source-3d' | 'etkdg-v3-seed42'
  rdkit_version: string
  meeko_version: string
  source_heavy_atoms: number
  flexibility?: LigandFlexibilityProfile | null
  emitted_branches?: number | null
  ring_cuts?: [number, number][]
}
export type ProjectArtifact = { path: string; label: string; role: string; size_bytes: number; sha256: string }
export type ViewerExportKind = 'coordinates' | 'viewport' | 'frames'
export type SavedViewerExport = { export_id: string; kind: ViewerExportKind; artifact_path: string; created_at: string;
  binding: { run_id: string; pair_id: string; pose: { attempt_id: string; source_ordinal: number } } }
export type RetainViewerExport = (kind: ViewerExportKind, data: Blob, signal: AbortSignal) => Promise<void>
export const viewerExportLabel: Record<ViewerExportKind, string> = {
  coordinates: 'Viewer coordinates', viewport: 'Viewport PNG', frames: 'Viewer timeline frames',
}

export interface PortableProject {
  project_id: string
  name: string
  target_name: string
  created_at: string
  artifacts: ProjectArtifact[]
  archived_structure_paths?: string[]
  viewer_exports?: SavedViewerExport[]
  library_sdf_records?: { artifact_path: string; descriptors?: LibraryDescriptors | null }[]
  ligand_preparations?: LibraryLigandPreparation[]
  receptor_preparations?: LibraryReceptorPreparation[]
  provider_records?: { provider: LibraryProvider; identifier: string; artifact_path: string; source_path: string; coordinates: keyof typeof PROVIDER_COORDINATES }[]
  runs: { run_id: string; profile: { scoring: ScoringProfile } }[]
}

const prefix = '/api/projects/portable'
const origin = 'http://127.0.0.1:8299'

async function request<T>(suffix = '', options?: RequestInit): Promise<T> {
  const response = await fetch(origin + prefix + suffix, options)
  if (!response.ok) {
    const body = await response.json().catch(() => null)
    throw new Error(typeof body?.detail === 'string' ? body.detail : `Project request failed (${response.status})`)
  }
  return response.json()
}

const jsonPost = (body: object): RequestInit => ({
  method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
})

export const listPortable = (signal?: AbortSignal) => request<{ projects: PortableProject[] }>('', { signal })
export const openPortable = (id: string, signal?: AbortSignal) => request<PortableProject>(`/${id}`, { signal })
export async function retainViewerExport(id: string, attempt: string, ordinal: number, input: [string, string],
  kind: ViewerExportKind, data: Blob, signal: AbortSignal) {
  if (data.size > 64 * 1024 * 1024) throw new Error('Project Viewer exports must not exceed 64 MiB. You can still download the file.')
  const [receptor, overlay] = await Promise.all(input.map(async value => {
    const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(value))
    return Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('')
  }))
  const query = new URLSearchParams({ receptor, overlay })
  return request<SavedViewerExport>(`/${id}/attempts/${attempt}/poses/${ordinal}/viewer-exports/${kind}?${query}`,
    { method: 'POST', headers: { 'Content-Type': data.type }, body: data, signal })
}
export const downloadViewerExport = (id: string, row: SavedViewerExport) =>
  downloadFile(`${prefix}/${id}/viewer-exports/${row.export_id}`,
    `helix-${row.kind}-pose-${row.binding.pose.source_ordinal}.${row.kind === 'viewport' ? 'png' : 'zip'}`)
export const readRunActivity = (id: string, signal?: AbortSignal) => request<
  { status: 'idle'; run_id: null } | { status: 'active' | 'interrupted'; run_id: string }
>(`/${id}/run-activity`, { signal, cache: 'no-store' })
export const createPortable = (name: string, legacyId?: string) =>
  request<PortableProject>('', jsonPost({ name, legacy_id: legacyId }))
export const copyPortable = (id: string, name: string) =>
  request<PortableProject>(`/${id}/copy`, jsonPost({ name }))
export const importPortable = (file: File) =>
  request<PortableProject>('/import', { method: 'POST', headers: { 'Content-Type': 'application/zip' }, body: file })

export function attachStructure(id: string, role: StructureRole, file: File) {
  const params = new URLSearchParams({ role, name: file.name })
  return request<PortableProject>(`/${id}/structures?${params}`, {
    method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: file,
  })
}

export interface SdfImportRecord {
  ordinal: number
  label: string
  status: 'imported' | 'duplicate' | 'rejected'
  reason: string | null
  artifact_path: string | null
}

export function importLibrarySdf(id: string, file: File, namingProperty: string) {
  const params = new URLSearchParams({ name: file.name, naming_property: namingProperty })
  return request<{ project: PortableProject; source_path: string | null; records: SdfImportRecord[] }>(
    `/${id}/library/sdf?${params}`, {
      method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: file,
    },
  )
}

export function importLibraryFile(id: string, file: File, role: StructureRole) {
  const params = new URLSearchParams({ name: file.name, role })
  return request<{ project: PortableProject; records: SdfImportRecord[] }>(`/${id}/library/files?${params}`, {
    method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: file,
  })
}

export async function exportPortable(project: PortableProject) {
  const name = project.name.replace(/[^A-Za-z0-9_-]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 80) || 'helix'
  const filename = `${name}.helixproject.zip`
  if (typeof window.electronAPI?.saveProjectArchive === 'function') {
    try {
      return await window.electronAPI.saveProjectArchive(project.project_id, filename) ? 'saved' : 'cancelled'
    } catch (error) {
      if (error instanceof Error) {
        const message = error.message.replace(/^Error invoking remote method '[^']+': Error: /, '')
        throw new Error(/^(?:ENOENT|EBUSY|EACCES|EPERM|ENOSPC|EISDIR|EXDEV)\b/.test(message)
          ? 'Could not write the archive. Choose a writable location with enough space.' : message)
      }
      throw error
    }
  }
  await downloadFile(`${prefix}/${project.project_id}/archive`, filename)
  return 'download-started'
}

export const importLibraryProvider = (id: string, provider: LibraryProvider, identifiers: string[]) =>
  request<{project: PortableProject; records: SdfImportRecord[]}>(`/${id}/library/providers`, jsonPost({ provider, identifiers }))

export type Vector = [number, number, number]
export type Grid = { center_angstrom: Vector; size_angstrom: Vector; spacing_angstrom?: number | null }
export type Placement = 'manual' | 'whole_receptor' | 'residue'
export type Pair = { job_id: string; receptor_version_id: string; ligand_version_id: string; grid_revision_id: string }
export interface Pose {
  key: { attempt_id: string; source_ordinal: number }
  model_serial: number
  score_kcal_mol: number
  rmsd_lower_angstrom: number | null
  rmsd_upper_angstrom: number | null
  native_run?: number
}
export interface Attempt {
  attempt_id: string
  job_id: string
  ordinal: number
  status: 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled' | 'interrupted'
  wall_seconds: number | null
  error: string | null
  poses: Pose[]
  config_path: string | null
  log_path: string | null
}
export type AttemptResources = {
  method: 'direct-process-sampling-v1'
  stages: { phase: 'autogrid' | 'docking'; samples: number; observed_cpu_seconds: number | null; peak_sampled_rss_bytes: number }[]
}
export interface RunSummary {
  plan: { run_id: string; pairs: Pair[]; structures: {version_id: string; artifact_path: string}[];
    profile: { executable_version: string; cpu_per_pair: number; scoring: ScoringProfile; search?: AutoDockSearch };
    grids: { revision_id: string; box: Grid; flexible_input?: {artifact_path: string} }[] }
  active: boolean
  attempts: Attempt[]
  structure_labels: Record<string, string>
  effective_configs: Record<string, string>
}
export type ScoringProfile = 'vina' | 'vinardo' | 'ad4' | 'autodock4' | 'qvinaw'
export const scoringLabel = (value: ScoringProfile) =>
  value === 'qvinaw' ? 'QuickVina-W' : value === 'autodock4' ? 'AutoDock4' : value === 'ad4' ? 'Vina (AD4 maps)' : value === 'vinardo' ? 'Vinardo' : 'Vina'
export type AutoDockSearch = 'lga' | 'ga' | 'local' | 'annealing'
export const autoDockSearchNames: Record<AutoDockSearch, string> = {
  lga: 'Lamarckian genetic algorithm', ga: 'Genetic algorithm', local: 'Local search', annealing: 'Simulated annealing',
}
export type AutoDockAnnealingMoves = {
  translation_angstrom: number; rotation_degrees: number; torsion_degrees: number
  translation_factor: number; rotation_factor: number; torsion_factor: number
}
export type AutoDockAnnealing = {
  cycles: number
  accepted_steps: number
  rejected_steps: number
  initial_rt_cal_per_mol: number
  state_selection: 'minimum' | 'last'
  moves?: AutoDockAnnealingMoves
  initialization?: { max_initial_energy_kcal_mol: number; max_attempts: number }
} & ({ schedule: 'linear' } | { schedule: 'geometric'; cooling_factor: number })
export type DockingCapabilities = { available: boolean; source: 'saved' | 'automatic' | 'environment';
  version: string | null; vina_error: string | null; vinardo_error: string | null; ad4_error: string | null;
  autogrid_version: string | null; autodock_version: string | null; autodock_error: string | null;
  qvinaw_version: string | null; qvinaw_error: string | null }
export const readDockingCapabilities = (signal?: AbortSignal) =>
  request<DockingCapabilities>('/tools/docking-capabilities', { signal })
export type RunRequest = {
  receptors: {artifact_path: string; grid: Grid; placement: Placement}[]; ligands: string[];
  scoring?: ScoringProfile; seed: number; exhaustiveness: number; concurrency: number; cpu_per_pair: number; cpu_budget: number; modes: number
  autodock?: { search: Exclude<AutoDockSearch, 'annealing'>; evaluations: number; population: number }
    | { search: 'annealing'; annealing: AutoDockAnnealing }
  energy_range?: number
}
const runPath = (id: string, runId: string) => `/${id}/runs/${runId}`
export const startRun = (id: string, settings: RunRequest) => request<{run_id: string}>(`/${id}/runs`, jsonPost(settings))
export const readRun = (id: string, runId: string, signal?: AbortSignal) => request<RunSummary>(runPath(id, runId), { signal })
export const cancelPairs = (id: string, run: string, job?: string) =>
  request(runPath(id, run) + '/cancel' + (job ? `?job_id=${encodeURIComponent(job)}` : ''), jsonPost({}))
export const recoverRun = (id: string, run: string) => request(runPath(id, run) + '/recover', jsonPost({}))
export const retryPair = (id: string, run: string, job: string, concurrency: number, cpuBudget: number) =>
  request(runPath(id, run) + '/retry', jsonPost({ job_ids: [job], concurrency, cpu_budget: cpuBudget }))
export const changeConcurrency = (id: string, run: string, concurrency: number) =>
  request(runPath(id, run) + '/concurrency', jsonPost({ concurrency }))
export const latestAttempts = (summary: RunSummary) => new Map(summary.attempts.map((attempt) => [attempt.job_id, attempt]))
export const readAttemptResources = (id: string, attempt: string, signal?: AbortSignal) =>
  request<AttemptResources>(`/${id}/attempts/${attempt}/resources`, { signal })
export const downloadAttempt = (id: string, attempt: string, kind: 'config' | 'log', extension = 'txt') =>
  downloadFile(`${prefix}/${id}/attempts/${attempt}/${kind}`, `${attempt}-${kind}.${extension}`)
export const downloadPose = (id: string, attempt: string, ordinal: number) =>
  downloadFile(`${prefix}/${id}/attempts/${attempt}/poses/${ordinal}`, `${attempt}-pose-${ordinal}.pdbqt`)

async function text(suffix: string, signal?: AbortSignal) {
  const res = await fetch(origin + prefix + suffix, { signal })
  if (!res.ok) throw new Error(`Could not read the selected project file (${res.status})`)
  return res.text()
}
export const readPose = (id: string, key: Pose['key'], signal?: AbortSignal) =>
  text(`/${id}/attempts/${key.attempt_id}/poses/${key.source_ordinal}`, signal)
export const readStructure = (id: string, version: string, signal?: AbortSignal) =>
  text(`/${id}/structures/${version}`, signal)
export const structureVersion = (artifactPath: string) => {
  const text = artifactPath.split('/').pop()?.split('.')[0] ?? ''
  return [text.slice(0, 8), text.slice(8, 12), text.slice(12, 16), text.slice(16, 20), text.slice(20)].join('-')
}
export function setLibraryVisibility(project: string, artifactPath: string, archived: boolean) {
  return request<PortableProject>(`/${project}/library/${structureVersion(artifactPath)}/visibility`,
    { ...jsonPost({ archived }), method: 'PUT' })
}
export async function previewLibraryStructure(project: string, artifactPath: string, signal?: AbortSignal) {
  const response = await fetch(origin + prefix + `/${project}/library/${structureVersion(artifactPath)}/preview`, { signal })
  if (!response.ok) {
    const body = await response.json().catch(() => null)
    throw new Error(typeof body?.detail === 'string' ? body.detail : 'Could not read the project structure')
  }
  return response.text()
}
export const calculateLibraryDescriptors = (project: string) =>
  request<{project: PortableProject; updated: number}>(`/${project}/library/descriptors`, jsonPost({}))
export const prepareLibraryLigand = (project: string, asset: string, generate_3d: boolean, flexibility?: LigandFlexibilityProfile) =>
  request<{project: PortableProject; preparation: LibraryLigandPreparation}>(
    `/${project}/library/${asset}/prepare`, jsonPost({ generate_3d, flexibility }),
  )

export type ProjectReceptorAnalysis = Omit<PDBAnalysis, 'pdb_path'> & { label: string;
  flexible_residue_candidates?: {id: string; name: string; chain: string}[] }
export type LibraryReceptorPreparation = {
  prepared_path: string; clean_path: string; meeko_version: string; flex_path?: string; flexible_residues?: string[]
  bond_locks?: ReceptorBondLock[]
}
export type ReceptorBondLock = { residue: string; atoms: [string, string] }
export type FlexibleBondGroup = { residue: string; bonds: ReceptorBondLock['atoms'][] }
type FlexibleReceptorOptions = Omit<PrepareReceptorRequest, 'pdb_path' | 'add_hydrogens'> & { flexible_residues?: string[] }
export type ProjectReceptorCleanResult = Omit<PrepareReceptorResponse, 'output_path' | 'clean_pdb_path'>
export type ReceptorEditOptions = { keep_chain: string; remove_water: boolean; remove_explicit_hydrogens: boolean; remove_hetero_codes: string[] }
export type ReceptorEditPreview = { preview_sha256: string; integrity: ProteinIntegrityComparison; removed_waters: number;
  removed_targeted_hetero: number; removed_hydrogens: number; warnings: string[] }
const receptorEditPath = (project: string, asset: string) =>
  `/${encodeURIComponent(project)}/library/${encodeURIComponent(asset)}/receptor-edit`
export const previewReceptorEdit = (project: string, asset: string, options: ReceptorEditOptions) =>
  request<ReceptorEditPreview>(`${receptorEditPath(project, asset)}/preview`, jsonPost(options))
export const saveReceptorEdit = (project: string, asset: string, options: ReceptorEditOptions, preview_sha256: string) =>
  request<{edit:{edited_path: string}}>(receptorEditPath(project, asset), jsonPost({ options, preview_sha256 }))
export const PQR_FORCE_FIELDS = ['PARSE', 'AMBER', 'CHARMM', 'TYL06', 'PEOEPB', 'SWANSON'] as const
export type FixerProfile = {
  method: 'pdbfixer'; replace_nonstandard: boolean; heterogens: 'keep' | 'water' | 'none';
  add_heavy: boolean; add_hydrogens: boolean; ph: number
}
export type PqrProfile = {
  method: 'pdb2pqr'; force_field: typeof PQR_FORCE_FIELDS[number]; propka: boolean; ph: number;
  debump: boolean; optimize_hydrogens: boolean; drop_water: boolean; neutral_n: boolean; neutral_c: boolean
}
export type ReceptorTransformProfile = FixerProfile | PqrProfile
export type ReceptorTransform = {
  source_path: string; output_path: string; profile: ReceptorTransformProfile; tool_version: string;
  engine_version: string; effective_arguments: string[]; output_atoms: number
}
const transformsPath = (project: string, asset: string) =>
  `/${encodeURIComponent(project)}/library/${encodeURIComponent(asset)}/receptor-transforms`
export const listReceptorTransforms = (project: string, asset: string) =>
  request<{ available: Record<ReceptorTransformProfile['method'], boolean>; outputs: ReceptorTransform[] }>(transformsPath(project, asset))
export const saveReceptorTransform = (project: string, asset: string, options: ReceptorTransformProfile) =>
  request<ReceptorTransform>(transformsPath(project, asset), jsonPost(options))
export const downloadReceptorTransform = (project: string, asset: string, row: ReceptorTransform) =>
  downloadFile(`${prefix}${transformsPath(project, asset)}/${structureVersion(row.output_path)}`,
    row.profile.method === 'pdbfixer' ? 'pdbfixer-receptor.pdb' : 'pdb2pqr-electrostatics.pqr')
export const analyzeLibraryReceptor = (project: string, asset: string) =>
  request<ProjectReceptorAnalysis>(`/${encodeURIComponent(project)}/library/${encodeURIComponent(asset)}/receptor-analysis`)
export const previewLibraryReceptorBonds = (project: string, asset: string, options: FlexibleReceptorOptions, signal?: AbortSignal) =>
  request<{ residues: FlexibleBondGroup[] }>(`/${project}/library/${asset}/flexible-bonds`, { ...jsonPost(options), signal })
export const prepareLibraryReceptor = (project: string, asset: string, options: FlexibleReceptorOptions & { bond_locks?: ReceptorBondLock[] }) =>
  request<{ result: ProjectReceptorCleanResult; preparation: LibraryReceptorPreparation }>(
    `/${encodeURIComponent(project)}/library/${encodeURIComponent(asset)}/prepare-receptor`, jsonPost(options),
  )

export const readPoseCoordinates = (id: string, key: Pose['key'], signal?: AbortSignal) =>
  request<{receptor: string; ligand: string}>(`/${id}/attempts/${key.attempt_id}/poses/${key.source_ordinal}/coordinates`, { signal })
    .then(({receptor, ligand}): [string, string] => [receptor, ligand])

export type PoseSceneStyle = 'cartoon' | 'ball-and-stick' | 'spacefill' | 'surface' | 'atoms'
export type PoseSceneCamera = {
  position: Vector; target: Vector; up: Vector; radius: number; radiusMax: number; fov: number
  mode: 'perspective' | 'orthographic'; fog: number; clipFar: boolean; minNear: number; minFar: number
}
export type PortablePoseScene = { id: number; name: string; camera: PoseSceneCamera; tint: string; representation: PoseSceneStyle | null }
export type PoseSceneList = {
  binding: {run_id: string; pair_id: string; receptor_version_id: string; ligand_version_id: string; pose: Pose['key'];
    receptor_sha256: string; overlay_sha256: string}
  revision: string | null; scenes: PortablePoseScene[]
}
const scenesPath = (id: string, key: Pose['key']) => `/${id}/attempts/${key.attempt_id}/poses/${key.source_ordinal}/scenes`
export const loadPoseScenes = (id: string, key: Pose['key'], signal: AbortSignal) =>
  request<PoseSceneList>(scenesPath(id, key), {signal})
export const savePoseScenes = (id: string, key: Pose['key'], state: PoseSceneList, signal: AbortSignal) =>
  request<PoseSceneList>(scenesPath(id, key), {...jsonPost(state), method: 'PUT', signal})

export interface Contact {
  kind: string; residue: string; receptor_atom: string; receptor_record: number; ligand_atom: string
  ligand_record: number; distance_angstrom: number; receptor_xyz: Vector; ligand_xyz: Vector
}
export interface ContactReport {
  method: string; pose: Pose['key']; receptor_version_id: string; model_serial: number; source_sha256: string
  sites: {site_id: string; chain: string; contacts: Contact[]}[]
}
const contactPath = (id: string, key: Pose['key']) => `/${id}/attempts/${key.attempt_id}/poses/${key.source_ordinal}/contacts`
export type PlipRow = {
  kind: string; source_id: number; metrics: [string, number][]; coordinates: [string, Vector][]
  atom_indices: [string, number[]][]; attributes: [string, string][]
}
type PlipSiteReport = { version: string; site: string; contacts: PlipRow[] }
export type CheckedPlipSite = {
  report: PlipSiteReport; origin: 'docked_pose' | 'retained_site'; center: Vector
  unmet_prerequisites: [string, string][]
}
export type PlipReport = {
  method: 'external-plip-local'; pose: Pose['key']; model_serial: number
  report: PlipSiteReport
  sites: CheckedPlipSite[]; unavailable_sites: [string, string][]
  unverified_classes: string[]; unmet_prerequisites: [string, string][]
}
const plipPath = (id: string, key: Pose['key']) =>
  `/${id}/attempts/${key.attempt_id}/poses/${key.source_ordinal}/plip-contacts`
export const loadPlipContacts = (id: string, key: Pose['key'], signal?: AbortSignal) =>
  request<PlipReport | null>(plipPath(id, key), { signal })
export const analyzePlipContacts = (id: string, key: Pose['key'], signal?: AbortSignal) =>
  request<PlipReport>(plipPath(id, key), { ...jsonPost({}), signal })
export const attachPlipReference = (id: string, key: Pose['key'], file: File, signal?: AbortSignal) =>
  request<PlipReport>(`/${id}/attempts/${key.attempt_id}/poses/${key.source_ordinal}/plip-site-reference`, {
    method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: file, signal,
  })
export const exportPlipContacts = (id: string, run: string, scope: 'table' | 'site' | 'best' | 'all',
  extra: Record<string, string>) =>
  downloadFile(`${prefix}${runPath(id, run)}/plip-contacts?${new URLSearchParams({ scope, ...extra })}`, `helix-plip-contacts-${scope}.csv`)
export const loadContacts = (id: string, key: Pose['key'], signal?: AbortSignal) =>
  request<ContactReport | null>(contactPath(id, key), { signal })
export const analyzeContacts = (id: string, key: Pose['key'], signal?: AbortSignal) =>
  request<ContactReport>(contactPath(id, key), { ...jsonPost({}), signal })
export const exportContacts = (id: string, run: string, scope: 'table' | 'site' | 'best' | 'all', extra: Record<string, string> = {}) =>
  downloadFile(`${prefix}${runPath(id, run)}/contacts?${new URLSearchParams({ scope, ...extra })}`, `helix-contacts-${scope}.csv`)
export const downloadAllAttemptPoses = (id: string, attempt: string) =>
  downloadFile(`${prefix}/${id}/attempts/${attempt}/poses`, `${attempt}-all-poses.pdbqt`)
export const downloadComplex = (id: string, attempt: string, ordinal: number) =>
  downloadFile(`${prefix}/${id}/attempts/${attempt}/poses/${ordinal}/complex`, `${attempt}-pose-${ordinal}-complex.pdb`)
export interface ContactNote { site_id: string; receptor_record: number; note: string }
const notePath = (id: string, key: Pose['key']) => `/${id}/attempts/${key.attempt_id}/poses/${key.source_ordinal}/annotations`
export const loadContactNotes = (id: string, key: Pose['key'], signal?: AbortSignal) =>
  request<ContactNote[]>(notePath(id, key), { signal })
export const saveContactNote = (id: string, key: Pose['key'], body: ContactNote) =>
  request<ContactNote[]>(notePath(id, key), { ...jsonPost(body), method: 'PUT' })
