import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import Alert from '@/components/shared/Alert'
import StructureViewer from '@/components/shared/StructureViewer'
import * as api from '@/lib/portableProjects'
import type { LibraryDescriptors, PortableProject, ProjectArtifact, StructureRole } from '@/lib/portableProjects'
import s from '@/styles/shared.module.css'
import p from './PortableProjects.module.css'

const tools = ['pdb', 'pdbqt', 'cif', 'mol2', 'sdf'] as const
const PAGE_SIZE = 20
const formatOf = (path: string) => tools.find((format) => path.endsWith(`.${format}`))
const labelFor = (item: ProjectArtifact) => item.label || 'Unnamed structure'
const descriptorFields = [
  ['molecular_weight_da', 'Molecular weight (Da)'],
  ['logp', 'Calculated logP'],
  ['tpsa_angstrom2', 'Polar surface area (Å²)'],
  ['donors', 'H-bond donors'],
  ['acceptors', 'H-bond acceptors'],
  ['rotatable_bonds', 'Rotatable bonds'],
] as const
const formatDescriptor = new Intl.NumberFormat('en', { maximumFractionDigits: 4 })

export default function ProjectLibrary({ project, disabled, onChange, onSaving }: {
  project: PortableProject
  disabled: boolean
  onChange: (project: PortableProject) => void
  onSaving: (saving: boolean) => void
}) {
  const [role, setRole] = useState<StructureRole>('receptor')
  const [query, setQuery] = useState('')
  const [format, setFormat] = useState('')
  const [showArchived, setShowArchived] = useState(false)
  const [descriptor, setDescriptor] = useState<Exclude<keyof LibraryDescriptors, 'rdkit_version'>>('molecular_weight_da')
  const [min, setMin] = useState('')
  const [max, setMax] = useState('')
  const [showDescriptor, setShowDescriptor] = useState(false)
  const [page, setPage] = useState(0)
  const [action, setAction] = useState<{ item: ProjectArtifact; archived: boolean } | null>(null)
  const [saving, setSaving] = useState(false)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const [preview, setPreview] = useState<{ item: ProjectArtifact; data?: string; error?: string } | null>(null)
  const previewRequest = useRef<AbortController | null>(null)
  const heading = useRef<HTMLHeadingElement>(null)
  const previewHeading = useRef<HTMLHeadingElement>(null)
  const confirmButton = useRef<HTMLButtonElement>(null)
  const trigger = useRef<HTMLElement | null>(null)
  const archived = new Set(project.archived_structure_paths)
  const entries = project.artifacts.filter((item) => item.role === role)
  const search = query.trim().toLowerCase()
  const descriptorIndex = new Map((project.library_sdf_records ?? []).map((row) => [row.artifact_path, row.descriptors]))
  const lower = min === '' ? -Infinity : Number(min)
  const upper = max === '' ? Infinity : Number(max)
  const rangeValid = lower <= upper
  const filterDescriptor = role === 'ligand' && showDescriptor && rangeValid && (min !== '' || max !== '')
  const field = descriptorFields.find(([key]) => key === descriptor)?.[1] ?? 'Descriptor'
  const canBackfill = (project.library_sdf_records ?? []).some(row => !row.descriptors && !archived.has(row.artifact_path))
  const visible = entries.filter((item) => {
    if (archived.has(item.path) !== showArchived || (format && formatOf(item.path) !== format)) return false
    if (search && !labelFor(item).toLowerCase().includes(search) && !api.structureVersion(item.path).includes(search)) return false
    if (!filterDescriptor) return true
    const number = descriptorIndex.get(item.path)?.[descriptor]
    return number !== undefined && number >= lower && number <= upper
  })
  const last = Math.max(0, Math.ceil(visible.length / PAGE_SIZE) - 1)
  const currentPage = Math.min(page, last)
  const contents = visible.slice(currentPage * PAGE_SIZE, (currentPage + 1) * PAGE_SIZE)

  useEffect(() => () => previewRequest.current?.abort(), [])
  useEffect(() => { if (action) confirmButton.current?.focus() }, [action])

  function closePreview(restore = true) {
    previewRequest.current?.abort()
    setPreview(null)
    if (restore) trigger.current?.focus()
  }

  function changeView() {
    closePreview(false)
    setPage(0)
    setAction(null)
    setError('')
    setNotice('')
  }

  async function loadPreview(item: ProjectArtifact, button: HTMLElement) {
    previewRequest.current?.abort()
    const request = new AbortController()
    previewRequest.current = request
    trigger.current = button
    setPreview({ item })
    requestAnimationFrame(() => previewHeading.current?.focus())
    try {
      const data = await api.previewLibraryStructure(project.project_id, item.path, request.signal)
      if (!request.signal.aborted) setPreview({ item, data })
    } catch (err) {
      if (!request.signal.aborted) setPreview({ item, error: err instanceof Error ? err.message : 'Preview failed' })
    }
  }

  return <section className={`${p.details} ${p.library}`} aria-labelledby="project-library-heading">
    <h3 id="project-library-heading" ref={heading} tabIndex={-1}>Structure Library</h3>
    <div className={`${s.actions} ${p.actions}`} aria-label="Structure library controls">
      <button className={role === 'receptor' ? s.btnPrimary : s.btnSecondary} aria-pressed={role === 'receptor'}
        disabled={saving || disabled} onClick={() => { changeView(); setRole('receptor') }}>Receptors</button>
      <button className={role === 'ligand' ? s.btnPrimary : s.btnSecondary} aria-pressed={role === 'ligand'}
        disabled={saving || disabled} onClick={() => { changeView(); setRole('ligand') }}>Ligands</button>
      <label><input type="checkbox" checked={showArchived} disabled={saving || disabled}
        onChange={(event) => { changeView(); setShowArchived(event.target.checked) }} /> Show Archived</label>
    </div>
    {entries.length > 0 && <div className={p.libraryFilters}>
      <label className={s.formGroup}><span className={s.label}>Filter by name or ID</span>
        <input className={s.input} value={query} disabled={saving} onChange={(event) => { setQuery(event.target.value); setPage(0) }} /></label>
      <div className={s.formGroup}><label className={s.label} htmlFor="project-library-format">Format</label>
        <select id="project-library-format" className={s.input} value={format} disabled={saving} onChange={(event) => { setFormat(event.target.value); setPage(0) }}>
          <option value="">All Formats</option>
          {tools.map((value) => <option key={value} value={value}>{value.toUpperCase()}</option>)}
        </select></div>
    </div>}
    {role === 'ligand' && entries.length > 0 && <details onToggle={(event) => { setShowDescriptor(event.currentTarget.open); setPage(0) }}>
      <summary>Advanced descriptor filters</summary>
      <div className={p.libraryFilters}>
        <div className={s.formGroup}><label className={s.label} htmlFor="library-descriptor">Descriptor</label>
          <select id="library-descriptor" className={s.input} value={descriptor} disabled={saving || disabled}
            onChange={(event) => { setDescriptor(event.target.value as typeof descriptor); setMin(''); setMax(''); setPage(0) }}>
            {descriptorFields.map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </select></div>
        <div className={p.libraryFilters}>
          <label className={s.formGroup}><span className={s.label}>Minimum</span>
            <input type="number" step="any" className={s.input} value={min} disabled={saving || disabled}
              onChange={(event) => { setMin(event.target.value); setPage(0) }} /></label>
          <label className={s.formGroup}><span className={s.label}>Maximum</span>
            <input type="number" step="any" className={s.input} value={max} disabled={saving || disabled}
              onChange={(event) => { setMax(event.target.value); setPage(0) }} /></label>
        </div>
      </div>
      {!rangeValid && <Alert message="Minimum must not exceed maximum. The range was not applied." />}
      <p className={p.description}>Calculated with RDKit from indexed SDF bond records. Active ranges hide entries without a value. Filters do not change the project.</p>
      <div className={`${s.actions} ${p.actions}`}>
        <button className={s.btnSecondary} disabled={saving || disabled || (!min && !max)}
          onClick={() => { setMin(''); setMax(''); setPage(0) }}>Clear Range</button>
        {canBackfill && <button className={s.btnSecondary} disabled={saving || disabled} onClick={async () => {
          setSaving(true); onSaving(true); setError(''); setNotice('Calculating descriptors…')
          try {
            const result = await api.calculateLibraryDescriptors(project.project_id)
            onChange(result.project)
            setNotice(result.updated ? `Calculated descriptors for ${result.updated} SDF records.` : 'No additional descriptors were available.')
          } catch (err) {
            setError(err instanceof Error ? err.message : 'Descriptor calculation failed')
            setNotice('')
          } finally { setSaving(false); onSaving(false) }
        }}>Calculate Missing</button>}
      </div>
    </details>}
    {notice && <p role="status" className={p.description}>{notice}</p>}
    {error && <Alert message={error} onDismiss={() => setError('')} />}
    {!visible.length && <p className={p.description}>No {showArchived ? 'archived' : 'active'} {role}s match this view.</p>}
    {!!visible.length && <div className={p.libraryTable}>
      <table className={s.table} aria-label={role === 'receptor' ? 'Project receptors' : 'Project ligands'}>
        <thead><tr><th>Name</th><th>Format</th>{role === 'ligand' && showDescriptor && <th>{field}</th>}<th>Actions</th></tr></thead>
        <tbody>{contents.map((item) => {
          const calculated = descriptorIndex.get(item.path)
          return <tr key={item.path}>
          <td className={p.name}>{labelFor(item)} <span className={p.role}>· {api.structureVersion(item.path).slice(0, 8)}</span>
            {project.provider_records?.filter(row => row.artifact_path === item.path).map(row => <div className={p.role}
              key={`${row.provider}:${row.identifier}:${row.source_path}`}>{api.PROVIDER_NAMES[row.provider]} · {row.identifier} · {api.PROVIDER_COORDINATES[row.coordinates]}</div>)}
          </td>
          <td>{formatOf(item.path)?.toUpperCase() ?? 'Unknown'}</td>
          {role === 'ligand' && showDescriptor && <td title={calculated ? `RDKit ${calculated.rdkit_version}` : undefined}>
            {calculated ? formatDescriptor.format(calculated[descriptor]) : 'Unavailable'}
          </td>}
          <td><div className={`${s.actions} ${p.actions}`}>
            <button className={`${s.btnSecondary} ${s.btnSmall}`} disabled={saving || disabled}
              aria-label={`Preview ${labelFor(item)}`} onClick={(event) => void loadPreview(item, event.currentTarget)}>Preview</button>
            {!showArchived && !disabled && !saving && descriptorIndex.has(item.path) && <Link className={`${s.btnSecondary} ${s.btnSmall}`}
              to={`/viewer?${new URLSearchParams({ project: project.project_id, prepareLigand: api.structureVersion(item.path) })}`}>Prepare Ligand</Link>}
            {!showArchived && !disabled && !saving && role === 'receptor' && item.path.endsWith('.pdb') && <Link className={`${s.btnSecondary} ${s.btnSmall}`}
              to={`/prepare?${new URLSearchParams({ project: project.project_id, receptor: api.structureVersion(item.path) })}`}>Prepare Receptor</Link>}
            <button className={`${s.btnSecondary} ${s.btnSmall}`} disabled={saving || disabled}
              aria-label={`${showArchived ? 'Restore' : 'Archive'} ${labelFor(item)}`} onClick={(event) => {
                trigger.current = event.currentTarget
                closePreview(false)
                setAction({ item, archived: !showArchived })
              }}>{showArchived ? 'Restore' : 'Archive'}</button>
          </div></td>
        </tr>})}</tbody>
      </table>
    </div>}
    {last > 0 && <div className={`${s.actions} ${p.actions}`}>
      <button className={s.btnSecondary} disabled={!currentPage} onClick={() => setPage(currentPage - 1)}>Previous Structures</button>
      <span className={p.role} aria-live="polite">Page {currentPage + 1} of {last + 1}</span>
      <button className={s.btnSecondary} disabled={currentPage === last} onClick={() => setPage(currentPage + 1)}>Next Structures</button>
    </div>}
    {action && <div className={p.details} role="group" aria-label="Confirm library change">
      <p className={p.description}>{action.archived
        ? `Archive ${labelFor(action.item)}? It will be hidden from new runs. Existing runs and files are kept.`
        : `Restore ${labelFor(action.item)} to the active library?`}</p>
      <div className={`${s.actions} ${p.actions}`}>
        <button className={s.btnSecondary} ref={confirmButton} disabled={saving} onClick={() => {
          setAction(null)
          trigger.current?.focus()
        }}>Cancel</button>
        <button className={s.btnPrimary} disabled={saving || disabled} onClick={async () => {
          setSaving(true)
          onSaving(true)
          setNotice('Updating the library…')
          setError('')
          try {
            onChange(await api.setLibraryVisibility(project.project_id, action.item.path, action.archived))
            setNotice(action.archived ? 'Structure archived. Existing runs were kept.' : 'Structure restored.')
            setAction(null)
            requestAnimationFrame(() => heading.current?.focus())
          } catch (err) {
            setError(err instanceof Error ? err.message : 'Library update failed')
            setNotice('')
          } finally { setSaving(false); onSaving(false) }
        }}>{action.archived ? 'Archive Structure' : 'Restore Structure'}</button>
      </div>
    </div>}
    {preview && <div className={p.details} role="region" aria-label="Library structure preview">
      <div className={p.header}>
        <h3 ref={previewHeading} tabIndex={-1}>{labelFor(preview.item)}</h3>
        <button className={s.btnSecondary} onClick={() => closePreview()}>Close Preview</button>
      </div>
      {preview.error ? <Alert message={preview.error} />
        : preview.data ? <StructureViewer key={preview.item.path} data={preview.data} format={formatOf(preview.item.path)}
          label={labelFor(preview.item)} height={320} withViewerStyles ligandPreview={preview.item.role === 'ligand'} />
        : <p className={p.description} role="status">Loading structure preview…</p>}
    </div>}
  </section>
}
