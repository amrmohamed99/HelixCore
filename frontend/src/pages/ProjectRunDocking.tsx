import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { Alert, TableSkeleton } from '@/components/shared'
import { useProjectRun } from '@/hooks/useProjectRun'
import { downloadCSV } from '@/lib/export'
import { annealingFields, annealingInitializationFields, annealingMoveFields, annealingOptions, customAnnealingMoves,
  changedAnnealingDraft, emptyAnnealingDraft, emptyDockingDraft, loadProfileDockingDraft, saveProfileDockingDraft,
  validAnnealingNumber } from '@/lib/projectDockingDraft'
import type { AnnealingDraft, DockingDraft } from '@/lib/projectDockingDraft'
import { autoGridIntervals, autoGridSpacing, projectGridGeometry } from '@/lib/projectGridGeometry'
import * as api from '@/lib/portableProjects'
import type { Attempt, DockingCapabilities, Placement, PortableProject, ScoringProfile } from '@/lib/portableProjects'
import ReceptorGridPreview from './ReceptorGridPreview'
import ProjectAttemptResources from './ProjectAttemptResources'
import s from '@/styles/shared.module.css'
import p from './ProjectRun.module.css'

const AXES = ['X', 'Y', 'Z'] as const
const STATUSES = ['queued', 'running', 'succeeded', 'failed', 'cancelled', 'interrupted'] as const
const FIELDS = ['Center X (Å)', 'Center Y (Å)', 'Center Z (Å)', 'Size X (Å)', 'Size Y (Å)', 'Size Z (Å)']
const EMPTY: string[] = ['', '', '', '20', '20', '20']
const keyOf = (path: string) => path.split('/').pop()?.split('.')[0] ?? ''
const labelFor = (artifact: PortableProject['artifacts'][number]) =>
  `${artifact.label || 'Structure'} · ${keyOf(artifact.path).slice(0, 6)}`

const PICKER_PAGE_SIZE = 20
type AnnealingField = (typeof annealingFields | typeof annealingMoveFields | typeof annealingInitializationFields)[number]

function AnnealingNumericField({ field: [key, label, min, max, integer], value, onChange }: {
  field: AnnealingField; value: AnnealingDraft; onChange: (next: string) => void
}) {
  const hint = useId()
  const valid = validAnnealingNumber(value[key], min, max, integer)
  return <label className={p.axis}>
    <span className={s.label}>{label}</span>
    <input className={s.input} type="number" required min={min} max={max} step={integer ? 1 : 'any'}
      value={value[key]} aria-invalid={!valid} aria-describedby={valid ? undefined : hint}
      onChange={event => onChange(event.target.value)} />
    {!valid && <span id={hint} className={p.muted}>{integer ? 'Whole number' : 'Enter a value'} from {min} to {max}.</span>}
  </label>
}

function DockingStructurePicker({ role, items, selected, disabled, onSelect }: {
  role: 'receptor' | 'ligand'
  items: PortableProject['artifacts']
  selected: ReadonlySet<string>
  disabled: boolean
  onSelect: (path: string, checked: boolean) => void
}) {
  const [query, setQuery] = useState('')
  const [page, setPage] = useState(0)
  const [selectedOnly, setSelectedOnly] = useState(false)
  const filter = useRef<HTMLInputElement>(null)
  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase()
    return items.filter(item => (!selectedOnly || selected.has(item.path)) &&
      (!needle || item.label.toLowerCase().includes(needle) || keyOf(item.path).includes(needle)))
  }, [items, query, selected, selectedOnly])
  const current = Math.min(page, Math.max(0, Math.ceil(filtered.length / PICKER_PAGE_SIZE) - 1))
  const first = current * PICKER_PAGE_SIZE
  const plural = role === 'receptor' ? 'Receptors' : 'Ligands'
  const move = (next: number) => {
    setPage(next)
    if (next === 0 || (next + 1) * PICKER_PAGE_SIZE >= filtered.length) filter.current?.focus()
  }
  return <fieldset className={p.group} disabled={disabled}>
    <legend className={s.label}>{plural}</legend>
    {items.length > PICKER_PAGE_SIZE && <>
      <label className={p.axis}>
        <span className={s.label}>Filter {plural.toLowerCase()} by name or ID</span>
        <input ref={filter} className={s.input} value={query} onChange={event => {setQuery(event.target.value); setPage(0)}} />
      </label>
      <label className={p.option}>
        <input type="checkbox" checked={selectedOnly} onChange={event => {setSelectedOnly(event.target.checked); setPage(0)}} />Show selected {plural.toLowerCase()}
      </label>
      <p className={p.muted} aria-live="polite">{selected.size} selected · {filtered.length
        ? `${first + 1}–${Math.min(first + PICKER_PAGE_SIZE, filtered.length)} of ${filtered.length}` : '0 matches'}</p>
    </>}
    {filtered.slice(first, first + PICKER_PAGE_SIZE).map(item => <label className={p.option} key={item.path}>
      <input type="checkbox" checked={selected.has(item.path)} onChange={event => onSelect(item.path, event.target.checked)} />
      {labelFor(item)}
    </label>)}
    {!items.length && <p className={p.muted}>Add a prepared {role} PDBQT in Project Manager.</p>}
    {!!items.length && !filtered.length && <p className={p.muted}>No {plural.toLowerCase()} match this view.</p>}
    {filtered.length > PICKER_PAGE_SIZE && <div className={p.actions}>
      <button type="button" className={s.btnSecondary} disabled={current === 0} onClick={() => move(current - 1)}>Previous {plural}</button>
      <button type="button" className={s.btnSecondary} disabled={first + PICKER_PAGE_SIZE >= filtered.length} onClick={() => move(current + 1)}>Next {plural}</button>
    </div>}
  </fieldset>
}

export default function ProjectRunDocking() {
  const [params, setParams] = useSearchParams()
  const projectId = params.get('project') ?? ''
  const runId = params.get('run') ?? ''
  const [projects, setProjects] = useState<PortableProject[] | null>(null)
  const [project, setProject] = useState<PortableProject | null>(null)
  const [draftOwner, setDraftOwner] = useState<string | null>(null)
  const [draftMessage, setDraftMessage] = useState('')
  const [draftError, setDraftError] = useState('')
  const [draftSaving, setDraftSaving] = useState(false)
  const [draftDecision, setDraftDecision] = useState(false)
  const [draft, setDraft] = useState<Record<string, string[]>>({})
  const [placements, setPlacements] = useState<Record<string, Placement>>({})
  const [ligands, setLigands] = useState<string[]>([])
  const [seed, setSeed] = useState('42')
  const [exhaustiveness, setExhaustiveness] = useState('8')
  const [modes, setModes] = useState('9')
  const [concurrency, setConcurrency] = useState('1')
  const [liveConcurrency, setLiveConcurrency] = useState('1')
  const [budget, setBudget] = useState('1')
  const [perPair, setPerPair] = useState('1')
  const [mapSpacing, setMapSpacing] = useState('0.375')
  const [energyRange, setEnergyRange] = useState('3')
  const [search, setSearch] = useState<api.AutoDockSearch>('lga')
  const [annealing, setAnnealing] = useState(emptyAnnealingDraft)
  const [moveControlsOpen, setMoveControlsOpen] = useState(false)
  const [searchRuns, setSearchRuns] = useState('9')
  const [evaluations, setEvaluations] = useState('250000')
  const [population, setPopulation] = useState('150')
  const [profile, setProfile] = useState<{ project: string; scoring: ScoringProfile } | null>(null)
  const [capabilities, setCapabilities] = useState<DockingCapabilities | null>(null)
  const [capabilityError, setCapabilityError] = useState('')
  const [checkingCapability, setCheckingCapability] = useState(false)
  const [showAdvanced, setShowAdvanced] = useState(false)
  const [capabilityRevision, setCapabilityRevision] = useState(0)
  const [toolChange, setToolChange] = useState('')
  const [toolMessage, setToolMessage] = useState<{text: string; error?: boolean}>()
  const [filter, setFilter] = useState<Attempt['status'] | ''>('')
  const [pending, setPending] = useState('')
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(0)
  const [switchProject, setSwitchProject] = useState<string | null>(null)
  const panel = useRef<HTMLDetailsElement>(null)
  const panelHeading = useRef<HTMLElement>(null)
  const projectPicker = useRef<HTMLSelectElement>(null)
  const keepDraft = useRef<HTMLButtonElement>(null)
  const runtime = useProjectRun(projectId, runId, revision)
  const state = runtime?.data
  const readyProject = project?.project_id === projectId && draftOwner === projectId ? project : null
  const supported = useMemo(() => {
    const archived = new Set(readyProject?.archived_structure_paths)
    return readyProject?.artifacts.filter(item => item.path.endsWith('.pdbqt') && !archived.has(item.path)) ?? []
  }, [readyProject])
  const receptors = useMemo(() => supported.filter(item => item.role === 'receptor'), [supported])
  const availableLigands = useMemo(() => supported.filter(item => item.role === 'ligand'), [supported])
  const requestedLigand = params.get('ligand')
  const requestedReceptor = params.get('receptor')
  const handedOff = supported.find(item => item.role === 'ligand' && api.structureVersion(item.path) === requestedLigand)?.path
  const handedReceptor = supported.find(item => item.role === 'receptor' && api.structureVersion(item.path) === requestedReceptor)?.path
  const selectedReceptors = Object.fromEntries(supported.filter(item => item.role === 'receptor' && (item.path in draft || item.path === handedReceptor))
    .map(item => [item.path, draft[item.path] ?? EMPTY]))
  const ligandChoices = useMemo(() => new Set(ligands), [ligands])
  const selectedLigands = availableLigands.filter(item => ligandChoices.has(item.path) || item.path === handedOff).map(item => item.path)
  const selectedReceptorPaths = new Set(Object.keys(selectedReceptors))
  const selectedLigandPaths = new Set(selectedLigands)
  const receptorCount = Object.keys(selectedReceptors).length
  const pairCount = receptorCount * selectedLigands.length
  const latest = state ? api.latestAttempts(state) : new Map<string, Attempt>()
  const unowned = !!state && !state.active && [...latest.values()].some((attempt) => ['queued', 'running'].includes(attempt.status))
  const scoring = profile?.project === projectId ? profile.scoring : 'vina'
  const flexByPath = new Map(readyProject?.receptor_preparations?.filter(row => row.flex_path)
    .map(row => [row.prepared_path, row]))
  const hasFlexible = Object.keys(selectedReceptors).some(path => flexByPath.has(path))
  const incompatibleFlex = hasFlexible && scoring !== 'vina'
  const standalone = scoring === 'autodock4'
  const usesAnnealing = standalone && search === 'annealing'
  const annealingSettings = usesAnnealing ? annealingOptions(annealing) : null
  const invalidAnnealing = usesAnnealing && !annealingSettings
  const quick = scoring === 'qvinaw'
  const usesMaps = standalone || scoring === 'ad4'
  const cpuPerPair = standalone ? 1 : Number(perPair)
  const capacityOkay = Number(concurrency) * cpuPerPair <= Number(budget)
  const scoringIssue = scoring === 'vina' ? '' : !capabilities ? 'Check engine support before starting this profile.'
    : (standalone ? capabilities.autodock_error : quick ? capabilities.qvinaw_error
      : usesMaps ? capabilities.ad4_error : capabilities.vinardo_error) || ''
  const spacing = autoGridSpacing(mapSpacing)
  const grids = Object.entries(selectedReceptors).map(([path, values]) => {
    const geometry = projectGridGeometry(values)
    return { path, values, geometry, intervals: usesMaps ? autoGridIntervals(geometry, spacing) : null }
  })
  const incompleteGrid = grids.some(({ geometry }) => !geometry)
  const invalidMapGeometry = usesMaps && (spacing === null || grids.some(({ intervals }) => !intervals))
  const draftUnavailable = !standalone && !quick && capabilities?.available === false
  const hasDraft = !!(receptorCount || selectedLigands.length || scoring !== 'vina' ||
    seed !== '42' || exhaustiveness !== '8' || modes !== '9' || concurrency !== '1' ||
    budget !== '1' || perPair !== '1' || mapSpacing !== '0.375' || energyRange !== '3' ||
    search !== 'lga' || searchRuns !== '9' || evaluations !== '250000' || population !== '150' || changedAnnealingDraft(annealing))
  const snapshot = useMemo<DockingDraft>(() => {
    const selected = Object.fromEntries(receptors.filter(item => item.path in draft || item.path === handedReceptor)
      .map(item => [item.path, draft[item.path] ?? EMPTY]))
    return {
      receptors: selected, placements: Object.fromEntries(Object.entries(placements).filter(([path]) => path in selected)),
      ligands: availableLigands.filter(item => ligandChoices.has(item.path) || item.path === handedOff).map(item => item.path),
      settings: { seed, exhaustiveness, modes, concurrency, budget, perPair, mapSpacing, energyRange,
        searchRuns, evaluations, population }, scoring, search, annealing,
    }
  }, [receptors, availableLigands, draft, placements, handedReceptor, handedOff, ligandChoices, seed, exhaustiveness,
    modes, concurrency, budget, perPair, mapSpacing, energyRange, searchRuns, evaluations, population, scoring, search, annealing])
  const canWrite = !!readyProject && !runId
  const lastRequested = useRef<{ project: string; value: string | null } | null>(null)
  const draftWrite = useRef(0)
  const activeDraftDecision = useRef(false)

  useLayoutEffect(() => {
    let cancelled = false
    ++draftWrite.current
    setSwitchProject(null)
    setDraftOwner(null)
    setDraftSaving(false)
    setDraftMessage('')
    setDraftError('')
    lastRequested.current = null
    void loadProfileDockingDraft(projectId).then(existing => {
      if (cancelled) return
      applySetup(existing.draft, projectId)
      if (existing.draft.scoring !== 'vina') setShowAdvanced(true)
      setDraftMessage(existing.restored && !existing.error ? 'Draft restored from this device.' : '')
      setDraftError(existing.error ? 'Could not restore the local draft or move it to the new storage. Edits can be saved as a new setup.' : '')
      lastRequested.current = { project: projectId, value: existing.restored ? JSON.stringify(existing.draft) : null }
      setDraftOwner(projectId)
    })
    return () => { cancelled = true; ++draftWrite.current }
  }, [projectId])

  useLayoutEffect(() => {
    if (!canWrite || activeDraftDecision.current || pending === 'Starting project docking…') return
    const value = hasDraft ? JSON.stringify(snapshot) : null
    if (lastRequested.current?.project === projectId && lastRequested.current.value === value) return
    lastRequested.current = { project: projectId, value }
    const request = ++draftWrite.current
    setDraftSaving(true)
    setDraftMessage('')
    setDraftError('')
    void saveProfileDockingDraft(projectId, hasDraft ? snapshot : null).then(saved => {
      if (draftWrite.current !== request) return
      setDraftSaving(false)
      setDraftError(saved ? '' : 'Could not save this draft on this device. Keep this view open to avoid losing edits.')
    })
  }, [canWrite, hasDraft, pending, projectId, snapshot])

  useEffect(() => {
    if (switchProject !== null) keepDraft.current?.focus()
  }, [switchProject])

  function applySetup(next: DockingDraft, id: string) {
    const values = next.settings
    setDraft(next.receptors); setPlacements(next.placements); setLigands(next.ligands)
    setProfile(next.scoring === 'vina' ? null : { project: id, scoring: next.scoring })
    setSeed(values.seed); setExhaustiveness(values.exhaustiveness); setModes(values.modes)
    setConcurrency(values.concurrency); setBudget(values.budget); setPerPair(values.perPair)
    setMapSpacing(values.mapSpacing); setEnergyRange(values.energyRange)
    setSearch(next.search); setSearchRuns(values.searchRuns); setEvaluations(values.evaluations); setPopulation(values.population)
    setAnnealing(next.annealing)
    setMoveControlsOpen(next.annealing.customizeInitialization || customAnnealingMoves(next.annealing))
  }

  function changeProject(value: string) {
    setFilter(''); setError(''); setNotice(''); setSwitchProject(null)
    setParams(value ? { project: value } : {}, { replace: value === projectId })
    requestAnimationFrame(() => projectPicker.current?.focus())
  }

  async function decideDraft(value: string, discard: boolean) {
    if (activeDraftDecision.current) return
    activeDraftDecision.current = true
    setDraftDecision(true)
    const request = ++draftWrite.current
    try {
      const saved = await saveProfileDockingDraft(projectId, discard ? null : snapshot)
      if (draftWrite.current !== request) return
      setDraftSaving(false)
      if (!saved) {
        setDraftError(discard ? 'Could not remove this draft from this device.' :
          'Could not save this draft on this device. Keep this view open to avoid losing edits.')
        return
      }
      setDraftError('')
      if (discard) {
        applySetup(emptyDockingDraft(), projectId)
        setDraftMessage('')
        lastRequested.current = { project: projectId, value: null }
      }
      changeProject(value)
    } finally {
      activeDraftDecision.current = false
      setDraftDecision(false)
    }
  }

  useEffect(() => {
    if (!showAdvanced || !projectId || runId) return
    const controller = new AbortController()
    setCheckingCapability(true)
    setCapabilities(null)
    setCapabilityError('')
    api.readDockingCapabilities(controller.signal).then(next => {
      if (!controller.signal.aborted) setCapabilities(next)
    }).catch((reason: Error) => {
      if (!controller.signal.aborted) setCapabilityError(reason.message)
    }).finally(() => { if (!controller.signal.aborted) setCheckingCapability(false) })
    return () => controller.abort()
  }, [showAdvanced, projectId, runId, capabilityRevision])

  async function changeTool(reset: boolean) {
    setToolChange(reset ? 'Restoring automatic selection…' : 'Waiting for executable selection…')
    setToolMessage(undefined)
    try {
      if (reset) {
        await window.electronAPI.resetProjectVina()
        setToolMessage({text: 'Automatic executable selection restored.'})
      } else {
        const version = await window.electronAPI.chooseProjectVina()
        if (!version) return
        setToolMessage({text: `Saved ${version} on this device.`})
      }
      setCapabilities(null)
      setCapabilityRevision(value => value + 1)
    } catch (reason) {
      setToolMessage({text: reason instanceof Error ? reason.message.replace(/^Error invoking remote method '[^']+': Error: /, '')
        : 'Could not update the executable setting.', error: true})
    } finally {
      setToolChange('')
    }
  }

  useEffect(() => {
    if (projectId && (requestedLigand || requestedReceptor)) panelHeading.current?.focus()
  }, [projectId, requestedLigand, requestedReceptor])

  useEffect(() => {
    const controller = new AbortController()
    api.listPortable(controller.signal).then(({ projects }) => {
      if (!controller.signal.aborted) setProjects(projects)
    }).catch((err: Error) => { if (!controller.signal.aborted) setError(err.message) })
    return () => controller.abort()
  }, [revision])

  useEffect(() => {
    if (!projectId) return
    if (panel.current) panel.current.open = true
    const controller = new AbortController()
    api.openPortable(projectId, controller.signal).then((data) => {
      if (!controller.signal.aborted) setProject(data)
    }).catch((err: Error) => { if (!controller.signal.aborted) setError(err.message) })
    return () => controller.abort()
  }, [projectId, revision])

  async function perform(label: string, action: () => Promise<void | string>, message = '') {
    setPending(label)
    setError('')
    setNotice('')
    try {
      const result = await action()
      setNotice(result ?? message)
      setRevision((value) => value + 1)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Project docking request failed')
    } finally {
      setPending('')
    }
  }

  const resultLink = (pair: api.Pair, row: Attempt) =>
    `/results?${new URLSearchParams({ project: projectId, run: runId, pair: pair.job_id, attempt: row.attempt_id })}`
  const runChoice = (value: string) => {
    setFilter('')
    setLiveConcurrency('1')
    const query = new URLSearchParams(params)
    if (value) query.set('run', value)
    else query.delete('run')
    setParams(query)
  }
  const scoreOf = (attempt: Attempt | undefined) => attempt?.poses.reduce((best, pose) =>
    Math.min(best, pose.score_kcal_mol), Infinity)
  const labels = state?.structure_labels ?? {}
  const uniqueLabels = new Map(Object.entries(labels).map(([id, label]) => [id,
    Object.values(labels).filter((name) => name === label).length > 1 ? `${label} · ${id.slice(0, 6)}` : label,
  ]))
  const safeCell = (value: string | undefined) => value && /^[\s]*[=+@-]/.test(value) ? `'${value}` : value

  return <section className={s.card} aria-label="Project Docking">
    <details ref={panel}>
      <summary ref={panelHeading} className={p.summary}>Project Docking</summary>
      <div className={p.section}>
        <p className={p.muted}>Run prepared structures from a portable project with a separate docking box for each receptor.</p>
        {(error || runtime?.error) && <Alert message={error || runtime?.error || ''} onDismiss={error ? () => setError('') : undefined} />}
        {(pending || notice) && <p className={p.muted} role="status">{pending || notice}</p>}
        {!projects && !error && <TableSkeleton rows={2} cols={3} />}
        {projects && projects.length === 0 && <p className={p.muted}>No portable projects yet. <Link to="/projects">Add one in Project Manager</Link>.</p>}
        {projects && projects.length > 0 && <div className={s.formGroup}>
          <label className={s.label} htmlFor="docking-project">Portable project</label>
          <select ref={projectPicker} className={s.input} id="docking-project" value={projectId} disabled={!!pending || switchProject !== null} onChange={(event) => {
            if (hasDraft && projectId) setSwitchProject(event.target.value)
            else changeProject(event.target.value)
          }}>
            <option value="">Select a project</option>
            {projects.map((item) => <option key={item.project_id} value={item.project_id}>{item.name}</option>)}
          </select>
        </div>}
        {switchProject !== null && <div className={p.group} role="group" aria-label="Unsaved docking setup">
          <p className={p.muted}>This setup has not been submitted. Discarding it does not affect recorded runs or stored files.</p>
          <div className={p.actions}>
            <button ref={keepDraft} type="button" className={s.btnSecondary} disabled={draftDecision} onClick={() => {
              setSwitchProject(null)
              requestAnimationFrame(() => projectPicker.current?.focus())
            }}>Keep Editing</button>
            {switchProject !== projectId && <button type="button" className={s.btnSecondary} disabled={!!pending || draftDecision}
              onClick={() => void decideDraft(switchProject, false)}>Save Draft and Switch</button>}
            <button type="button" className={s.btnDanger} disabled={!!pending || draftDecision}
              onClick={() => void decideDraft(switchProject, true)}>Discard Setup</button>
          </div>
        </div>}
        {projectId && !readyProject && !error && <TableSkeleton rows={2} cols={3} />}
        {readyProject && <div className={s.formGroup}>
          <label className={s.label} htmlFor="project-docking-run">Project run</label>
          <select id="project-docking-run" className={s.input} value={runId} disabled={!!pending || draftDecision}
            onChange={(event) => runChoice(event.target.value)}>
            <option value="">Set up a new run</option>
            {readyProject.runs.map(({ run_id, profile }, index) => <option key={run_id} value={run_id}>Run {index + 1} · {api.scoringLabel(profile.scoring)} · {run_id.slice(0, 8)}</option>)}
          </select>
        </div>}
        {readyProject && !runId && <form className={p.section} {...(draftDecision ? { inert: '' } : {})} onSubmit={(event) => {
          event.preventDefault()
          if (switchProject !== null || pending || scoringIssue || draftUnavailable || toolChange || invalidMapGeometry || incompatibleFlex || incompleteGrid || invalidAnnealing) return
          void perform('Starting project docking…', async () => {
            const autodock: api.RunRequest['autodock'] = !standalone ? undefined
              : search === 'annealing' ? (annealingSettings ? { search, annealing: annealingSettings } : undefined)
              : { search, evaluations: Number(evaluations), population: Number(population) }
            const next = await api.startRun(projectId, {
              receptors: grids.map(({ path: artifact_path, geometry }) => {
                if (!geometry) throw new Error('Enter all six grid values for each selected receptor.')
                return { artifact_path, placement: placements[artifact_path] || 'manual',
                  grid: { center_angstrom: geometry.center, size_angstrom: geometry.size,
                    ...(usesMaps && spacing !== null ? { spacing_angstrom: spacing } : {}) } }
              }),
              ligands: selectedLigands, scoring, seed: Number(seed), exhaustiveness: Number(exhaustiveness),
              modes: Number(standalone ? searchRuns : modes),
              concurrency: Number(concurrency), cpu_per_pair: cpuPerPair, cpu_budget: Number(budget),
              ...(autodock ? { autodock } : {}),
              ...(quick ? { energy_range: Number(energyRange) } : {}),
            })
            const removed = await saveProfileDockingDraft(projectId, null)
            applySetup(emptyDockingDraft(), projectId)
            setDraftMessage('')
            lastRequested.current = { project: projectId, value: null }
            setParams({ project: projectId, run: next.run_id })
            return removed ? '' : 'Run recorded. The previous local draft could not be removed.'
          })
        }}>
          {draftError && <Alert message={draftError} />}
          {hasDraft && <div className={p.actions}>
            <p className={p.muted} role="status">{draftError ? 'The latest draft change is not saved.' :
              `${draftSaving ? 'Saving draft…' : draftMessage || 'Draft saved on this device.'} Not included in project archives.`}</p>
            {switchProject === null && <button type="button" className={s.btnSecondary} disabled={!!pending}
              onClick={() => setSwitchProject(projectId)}>Discard Local Draft…</button>}
          </div>}
          {requestedLigand && !handedOff && <Alert message="The linked ligand is not available in this project. Select another prepared ligand or restore it in Project Manager." />}
          {requestedReceptor && !handedReceptor && <Alert message="The linked receptor is not available in this project. Select another prepared receptor or restore it in Project Manager." />}
          <div className={p.choices}>
            {(['receptor', 'ligand'] as const).map(role => <DockingStructurePicker key={`${projectId}/${role}`}
              role={role} disabled={!!pending} items={role === 'receptor' ? receptors : availableLigands}
              selected={role === 'receptor' ? selectedReceptorPaths : selectedLigandPaths}
              onSelect={(path, checked) => {
                if (role === 'receptor') {
                  if (checked) setPlacements(old => ({ ...old, [path]: 'manual' }))
                  setDraft(old => {
                    const next = { ...old }
                    if (checked) next[path] = [...EMPTY]
                    else delete next[path]
                    return next
                  })
                } else {
                  setLigands(old => checked ? [...old, path] : old.filter(item => item !== path))
                }
                if (!checked && path === (role === 'receptor' ? handedReceptor : handedOff)) {
                  const query = new URLSearchParams(params)
                  query.delete(role)
                  setParams(query, { replace: true })
                }
              }} />)}
          </div>
          {grids.map(({ path, values, intervals }) => <fieldset key={path} className={p.group} disabled={!!pending}>
            <legend className={s.label}>Grid · {supported.find((item) => item.path === path)?.label || keyOf(path)}</legend>
            {flexByPath.has(path) && <p className={p.muted}>Flexible side chains: {flexByPath.get(path)?.flexible_residues?.join(', ')}</p>}
            {!!flexByPath.get(path)?.bond_locks?.length && <p className={p.muted}>Locked bonds: {flexByPath.get(path)?.bond_locks?.map(
              lock => `${lock.residue} ${lock.atoms.join('–')}`).join(', ')}</p>}
            <div className={p.grid}>
              {values.map((value, index) => <label className={p.axis} key={FIELDS[index]}>
                <span className={s.label}>{FIELDS[index]}</span>
                <input className={s.input} type="number" step="any" required
                  min={index >= 3 ? (usesMaps ? .2 : 1) : undefined} max={index >= 3 ? 126 : undefined} value={value}
                  onChange={(event) => {
                    const value = event.target.value
                    setPlacements((old) => ({ ...old, [path]: 'manual' }))
                    setDraft((old) => ({ ...old, [path]: (old[path] ?? EMPTY).map((cell, i) => i === index ? value : cell) }))
                  }} />
              </label>)}
            </div>
            {usesMaps && <p className={p.muted}>{intervals
              ? `AutoGrid intervals: ${intervals.join(' × ')} at ${spacing} Å`
              : spacing === null ? 'Enter a spacing from 0.100 to 1.000 Å with no more than three decimal places in Advanced docking settings.'
                : 'Enter a center to three decimal places and edge lengths that are exact even multiples of the spacing. A preview of an invalid box is not a runnable grid.'}</p>}
            <ReceptorGridPreview project={projectId} path={path} values={values} mapSpacing={usesMaps ? spacing : undefined} onApply={(next, placement) => {
              setDraft((old) => ({ ...old, [path]: next }))
              setPlacements((old) => ({ ...old, [path]: placement }))
            }} />
          </fieldset>)}
          <details onToggle={event => { if (event.currentTarget.open) setShowAdvanced(true) }}>
            <summary className={p.summary}>Advanced docking settings</summary>
            <div className={p.actions}>
              <label className={p.axis}>
                <span className={s.label}>Scoring profile</span>
                <select className={s.select} disabled={!!pending} value={scoring}
                  onChange={event => setProfile({ project: projectId, scoring: event.target.value as ScoringProfile })}>
                  <option value="vina">Vina (default)</option>
                  <option value="vinardo" disabled={!capabilities || !!capabilities.vinardo_error}>Vinardo</option>
                  <option value="ad4" disabled={!capabilities || !!capabilities.ad4_error}>Vina (AD4 maps)</option>
                  <option value="autodock4" disabled={!capabilities?.autodock_version || !!capabilities.autodock_error}>AutoDock4 (standalone)</option>
                  <option value="qvinaw" disabled={!capabilities?.qvinaw_version || !!capabilities.qvinaw_error}>QuickVina-W</option>
                </select>
              </label>
              <button type="button" className={s.btnSecondary} disabled={!!pending || scoring === 'vina'}
                onClick={() => setProfile(null)}>Reset scoring profile</button>
            </div>
            <p className={p.muted}>{quick
              ? 'QuickVina-W uses its own search and fixed scoring. Compare scores only within the same profile.'
              : 'Vina (AD4 maps) and standalone AutoDock4 use different search engines. Scores from different profiles are not directly comparable.'}</p>
            {usesMaps ? <div className={p.section}>
              <label className={p.axis}>
                <span className={s.label}>AutoGrid spacing (Å)</span>
                <input className={s.input} type="number" min={.1} max={1} step={.001} value={mapSpacing}
                  disabled={!!pending} onChange={event => setMapSpacing(event.target.value)} />
              </label>
              <p className={p.muted}>AutoGrid generates maps for each selected pair. Each edge must span 2–126 even intervals.</p>
              {capabilities?.autogrid_version && <p className={p.muted}>{capabilities.autogrid_version}</p>}
            </div> : !quick && capabilities?.ad4_error && !capabilities.vina_error &&
              <p className={p.muted}>Vina (AD4 maps) unavailable: {capabilities.ad4_error}</p>}
            {checkingCapability && <p className={p.muted} role="status">Checking the installed docking tools…</p>}
            {standalone && <div className={p.section}>
              <label className={p.axis}>
                <span className={s.label}>AutoDock4 search method</span>
                <select className={s.select} value={search} disabled={!!pending}
                  onChange={event => setSearch(event.target.value as api.AutoDockSearch)}>
                  {Object.entries(api.autoDockSearchNames).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
                </select>
              </label>
              <p className={p.muted}>{capabilities?.autodock_version || 'AutoDock4 executable not verified'} · One CPU per pair.</p>
            </div>}
            {quick && <p className={p.muted}>{capabilities?.qvinaw_version || 'QuickVina-W executable not verified'} · Rigid receptor only.</p>}
            {capabilities && !standalone && !quick && <p className={p.muted}>
              {capabilities.source === 'environment' ? 'Environment override (HELIX_VINA)' : capabilities.source === 'saved'
                ? 'Executable saved on this device' : 'Automatic executable selection'}
              {capabilities.version && ` · ${capabilities.version}`}
            </p>}
            {(capabilityError || (!standalone && !quick && (capabilities?.vina_error || capabilities?.vinardo_error))) &&
              <p className={p.muted} role="status">{capabilityError || capabilities?.vina_error || capabilities?.vinardo_error}</p>}
            {!quick && capabilities?.autodock_error && <p className={p.muted}>AutoDock4 unavailable: {capabilities.autodock_error}</p>}
            {!standalone && capabilities?.qvinaw_error && <p className={p.muted}>QuickVina-W unavailable: {capabilities.qvinaw_error}</p>}
            {!standalone && !quick && typeof window.electronAPI?.chooseProjectVina === 'function' && capabilities?.source !== 'environment' && <div className={p.actions}>
              <button type="button" className={s.btnSecondary} disabled={!!pending || !!toolChange || checkingCapability}
                onClick={() => void changeTool(false)}>Choose Vina executable…</button>
              {capabilities?.source === 'saved' && <button type="button" className={s.btnSecondary}
                disabled={!!pending || !!toolChange || checkingCapability}
                onClick={() => void changeTool(true)}>Use automatic executable</button>}
            </div>}
            {toolChange && <p className={p.muted} role="status">{toolChange}</p>}
            {toolMessage && (toolMessage.error ? <Alert message={toolMessage.text} /> : <p className={p.muted} role="status">{toolMessage.text}</p>)}
            {usesAnnealing && <fieldset className={p.group} disabled={!!pending}>
              <legend className={s.label}>Simulated annealing settings</legend>
              <div className={p.section}>
                <div className={p.choices}>
                  <label className={p.axis}>
                    <span className={s.label}>Cooling schedule</span>
                    <select className={s.select} value={annealing.schedule}
                      onChange={event => setAnnealing(value => ({ ...value, schedule: event.target.value === 'geometric' ? 'geometric' : 'linear' }))}>
                      <option value="linear">Linear</option>
                      <option value="geometric">Geometric</option>
                    </select>
                  </label>
                  <label className={p.axis}>
                    <span className={s.label}>State retained per cycle</span>
                    <select className={s.select} value={annealing.state_selection}
                      onChange={event => setAnnealing(value => ({ ...value, state_selection: event.target.value === 'last' ? 'last' : 'minimum' }))}>
                      <option value="minimum">Lowest energy</option>
                      <option value="last">Last state</option>
                    </select>
                  </label>
                </div>
                <div className={p.grid}>
                  {annealingFields.filter(([key]) => key !== 'cooling_factor' || annealing.schedule === 'geometric')
                    .map(field => <AnnealingNumericField key={field[0]} field={field} value={annealing}
                      onChange={next => setAnnealing(value => ({ ...value, [field[0]]: next }))} />)}
                </div>
                <p className={p.muted}>RT is the gas constant times the starting temperature. Each independent search run records one pose.</p>
                <details open={moveControlsOpen} onToggle={event => setMoveControlsOpen(event.currentTarget.open)}>
                  <summary className={p.summary}>Move sizes and initialization</summary>
                  <div className={p.section}>
                    <p className={p.muted}>Step sizes apply to the first cycle. A factor of 1 keeps that step size unchanged.</p>
                    <div className={p.projections}>
                      {annealingMoveFields.map(field => <AnnealingNumericField key={field[0]} field={field} value={annealing}
                        onChange={next => setAnnealing(value => ({ ...value, [field[0]]: next }))} />)}
                    </div>
                    <label className={p.option}>
                      <input type="checkbox" checked={annealing.customizeInitialization}
                        onChange={event => setAnnealing(value => ({ ...value, customizeInitialization: event.target.checked }))} />
                      Customize initial-state search
                    </label>
                    {annealing.customizeInitialization && <>
                      <div className={p.choices}>
                        {annealingInitializationFields.map(field => <AnnealingNumericField key={field[0]} field={field} value={annealing}
                          onChange={next => setAnnealing(value => ({ ...value, [field[0]]: next }))} />)}
                      </div>
                      <p className={p.muted}>If a starting state exceeds the energy target, AutoDock4 tries another. At the attempt limit it can continue with the lowest-energy state found.</p>
                    </>}
                  </div>
                </details>
              </div>
            </fieldset>}
            <div className={p.grid}>
              {[
                ['Random seed', seed, setSeed, 2147483647],
                ...(standalone ? usesAnnealing ? [] : [
                  ['Energy evaluations per run', evaluations, setEvaluations, 10000000, 250],
                  ['Search population', population, setPopulation, 300, 2],
                ] : [['Exhaustiveness', exhaustiveness, setExhaustiveness, 128], ['CPUs per pair', perPair, setPerPair, 256]]),
                standalone ? ['Search runs per pair', searchRuns, setSearchRuns, 50] : ['Maximum poses', modes, setModes, 50],
                ...(quick ? [['Pose energy range (kcal/mol)', energyRange, setEnergyRange, 100, 0, 'any']] : []),
                ['Parallel pairs', concurrency, setConcurrency, 32], ['Total CPU budget', budget, setBudget, 256],
              ].map(([label, value, setter, max, min, step]) => <label className={p.axis} key={String(label)}>
                <span className={s.label}>{String(label)}</span>
                <input className={s.input} type="number" required step={String(step ?? 1)} min={Number(min ?? 1)} max={Number(max)}
                  value={value as string} disabled={!!pending} onChange={(event) => (setter as (value: string) => void)(event.target.value)} />
              </label>)}
            </div>
          </details>
          {!capacityOkay && <p className={p.muted}>Parallel pairs × CPUs per pair must fit the total CPU budget.</p>}
          {incompatibleFlex && <p className={p.muted} role="status">Select Vina (default) to use this flexible receptor.</p>}
          {invalidMapGeometry && <p className={p.muted} role="status">Check the AD4 map spacing and physical box dimensions before starting.</p>}
          {invalidAnnealing && <p className={p.muted} role="status">Enter simulated annealing values within the allowed ranges before starting.</p>}
          <div className={p.actions}>
            <button type="submit" className={s.btnPrimary} disabled={switchProject !== null || !!pending || !!toolChange || !pairCount || pairCount > 256 || !capacityOkay || !!scoringIssue || draftUnavailable || invalidMapGeometry || incompatibleFlex || incompleteGrid || invalidAnnealing}>Start Project Run</button>
            <span className={p.muted}>{receptorCount} receptors × {selectedLigands.length} ligands = {pairCount} pairs · {api.scoringLabel(scoring)}</span>
          </div>
        </form>}
        {runId && !runtime && <TableSkeleton rows={3} cols={4} />}
        {state && <div className={p.section} aria-label="Project pair queue">
          <div className={p.header}>
            <h2 className={`${s.cardTitle} ${p.heading}`}>Pair Queue</h2>
            <div className={p.actions}>
              {state.active && <button className={s.btnDanger} disabled={!!pending} onClick={() => void perform(
                'Requesting cancellation…', () => api.cancelPairs(projectId, runId).then(() => undefined), 'Cancellation requested',
              )}>Cancel Run</button>}
              {unowned && <button className={s.btnSecondary} disabled={!!pending} onClick={() => void perform(
                'Recovering unfinished pairs…', () => api.recoverRun(projectId, runId).then(() => undefined), 'Unfinished pairs marked interrupted',
              )}>Recover Interrupted Run</button>}
              <button className={s.btnSecondary} onClick={() => downloadCSV(
                ['Job ID', 'Receptor', 'Ligand', 'Grid revision', 'Attempt ID', 'Attempt', 'Status', 'Wall seconds', 'Scoring profile'],
                state.plan.pairs.map((pair) => {
                  const row = latest.get(pair.job_id)
                  return [pair.job_id, safeCell(uniqueLabels.get(pair.receptor_version_id)), safeCell(uniqueLabels.get(pair.ligand_version_id)), pair.grid_revision_id,
                    row?.attempt_id, row?.ordinal, row?.status, row?.wall_seconds, api.scoringLabel(state.plan.profile.scoring)]
                }), 'helix-project-queue.csv',
              )}>Export Queue CSV</button>
            </div>
          </div>
          <p className={p.muted} role="status">{state.plan.pairs.length} pairs · {STATUSES.map((status) =>
            `${[...latest.values()].filter((row) => row.status === status).length} ${status}`).join(' · ')}</p>
          <p className={p.muted}>{api.scoringLabel(state.plan.profile.scoring)} scoring · {state.plan.profile.executable_version}. Open Process resources on a recorded attempt to see available samples.</p>
          {state.plan.profile.search && <p className={p.muted}>Search method: {api.autoDockSearchNames[state.plan.profile.search]}</p>}
          {state.active && <div className={p.actions}>
            <label className={s.label} htmlFor="project-live-parallel">Parallel pairs</label>
            <input className={s.input} id="project-live-parallel" type="number" min={1} max={32}
              value={liveConcurrency} onChange={(event) => setLiveConcurrency(event.target.value)} />
            <button className={s.btnSecondary} disabled={!!pending} onClick={() => void perform('Updating capacity…', () =>
              api.changeConcurrency(projectId, runId, Number(liveConcurrency)).then(() => undefined), 'Capacity updated')}>Apply Capacity</button>
          </div>}
          <div className={p.actions}>
            <label className={s.label} htmlFor="project-status-filter">Filter pairs</label>
            <select className={s.input} id="project-status-filter" value={filter} onChange={(event) => setFilter(event.target.value as typeof filter)}>
              <option value="">All statuses</option>{STATUSES.map((status) => <option key={status}>{status}</option>)}
            </select>
          </div>
          {filter && ![...latest.values()].some((row) => row.status === filter) && <p className={p.muted}>No pairs match this status.</p>}
          <div className={s.tableScroll}><table className={s.table} aria-label="Project pair attempts">
            <thead><tr><th>Receptor</th><th>Ligand</th><th>Status</th><th>Time</th><th>Actions</th></tr></thead>
            <tbody>{state.plan.pairs.map((pair) => {
              const row = latest.get(pair.job_id)
              if (!row || (filter && row.status !== filter)) return null
              return <tr key={pair.job_id}>
                <td>{uniqueLabels.get(pair.receptor_version_id)}</td><td>{uniqueLabels.get(pair.ligand_version_id)}</td>
                <td>{row.status} · attempt {row.ordinal}{row.error && <div className={p.muted}>{row.error}</div>}</td>
                <td>{row.wall_seconds == null ? '—' : `${row.wall_seconds.toFixed(1)} s`}</td>
                <td className={p.tableCell}><div className={p.actions}>
                  {row.poses.length > 0 && <Link className={`${s.btnSecondary} ${s.btnSmall}`} to={resultLink(pair, row)}>Review Poses</Link>}
                  {row.log_path && <button className={`${s.btnSecondary} ${s.btnSmall}`} disabled={!!pending}
                    onClick={() => void perform('Exporting log…', () => api.downloadAttempt(projectId, row.attempt_id, 'log'))}>Log</button>}
                  {row.config_path && row.status === 'succeeded' && state.plan.profile.scoring === 'autodock4' &&
                    <button className={`${s.btnSecondary} ${s.btnSmall}`} disabled={!!pending}
                      onClick={() => void perform('Exporting parameters…', () => api.downloadAttempt(projectId, row.attempt_id, 'config', 'dpf'))}>Download DPF</button>}
                  {state.active && ['queued', 'running'].includes(row.status) && <button className={`${s.btnSecondary} ${s.btnSmall}`}
                    disabled={!!pending} onClick={() => void perform('Requesting cancellation…', () =>
                      api.cancelPairs(projectId, runId, row.job_id).then(() => undefined), 'Pair cancellation requested')}>Cancel Pair</button>}
                  {!state.active && !unowned && ['failed', 'interrupted'].includes(row.status) && <button className={`${s.btnSecondary} ${s.btnSmall}`}
                    disabled={!!pending} onClick={() => void perform('Retrying pair…', () =>
                      api.retryPair(projectId, runId, row.job_id, 1, state.plan.profile.cpu_per_pair).then(() => undefined))}>Retry Pair</button>}
                </div>{row.log_path && <ProjectAttemptResources key={row.attempt_id} project={projectId} attempt={row.attempt_id} />}</td>
              </tr>
            })}</tbody>
          </table></div>
          <details><summary className={p.summary}>Pair Scores · kcal/mol</summary>
            <div className={p.heatmap}><table className={s.table} aria-label="Receptor ligand score matrix">
              <thead><tr><th>Receptor</th>{[...new Set(state.plan.pairs.map((pair) => pair.ligand_version_id))].map((id) =>
                <th key={id}>{uniqueLabels.get(id)}</th>)}</tr></thead>
              <tbody>{[...new Set(state.plan.pairs.map((pair) => pair.receptor_version_id))].map((rec) =>
                <tr key={rec}><th>{uniqueLabels.get(rec)}</th>{state.plan.pairs.filter((pair) => pair.receptor_version_id === rec).map((pair) => {
                  const row = latest.get(pair.job_id)
                  const score = scoreOf(row)
                  return <td key={pair.job_id}>{row && score !== undefined && Number.isFinite(score)
                    ? <Link className={s.badgeAccent} to={resultLink(pair, row)}>{score.toFixed(3)}</Link> : row?.status ?? '—'}</td>
                })}</tr>)}</tbody>
            </table></div>
          </details>
          <details><summary className={p.summary}>Effective Grid Configurations</summary>
            {state.plan.grids.map((grid) => <div key={grid.revision_id}>
              <p className={p.muted}>Grid {grid.revision_id.slice(0, 8)} · center {AXES.map((_, i) => grid.box.center_angstrom[i]).join(', ')} Å</p>
              <pre className={p.config}>{state.effective_configs[grid.revision_id]}</pre>
            </div>)}
          </details>
        </div>}
      </div>
    </details>
  </section>
}
