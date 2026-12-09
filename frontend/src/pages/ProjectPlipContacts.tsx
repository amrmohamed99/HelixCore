import { useEffect, useRef, useState } from 'react'
import { Alert, TableSkeleton } from '@/components/shared'
import StructureViewer from '@/components/shared/StructureViewer'
import * as api from '@/lib/portableProjects'
import type { PlipReport, PlipRow, Vector } from '@/lib/portableProjects'
import s from '@/styles/shared.module.css'
import p from './ProjectRun.module.css'

const classes = [
  ['hydrophobic_interaction', 'Hydrophobic'], ['hydrogen_bond', 'H-bond'],
  ['water_bridge', 'Water bridge'], ['salt_bridge', 'Salt bridge'], ['pi_stack', 'π-stacking'],
  ['pi_cation_interaction', 'π-cation'], ['halogen_bond', 'Halogen bond'], ['metal_complex', 'Metal coordination'],
] as const
const exportsByScope = [
  ['table', 'Export Current Table'], ['site', 'Export Site Tables'],
  ['best', 'Export Best Poses Contacts'], ['all', 'Export All Poses Contacts'],
] as const
const metrics: Record<string, [string, string]> = {
  dist: ['Distance', 'Å'], centdist: ['Centroid distance', 'Å'], angle: ['Angle', '°'], offset: ['Offset', 'Å'],
  'dist_h-a': ['Hydrogen–acceptor', 'Å'], 'dist_d-a': ['Donor–acceptor', 'Å'],
  'dist_a-w': ['Acceptor–water', 'Å'], 'dist_d-w': ['Donor–water', 'Å'],
  don_angle: ['Donor angle', '°'], acc_angle: ['Acceptor angle', '°'], water_angle: ['Water angle', '°'],
  rms: ['Geometry-fit RMS', ''],
}
function message(error: unknown) {
  const detail = error instanceof Error ? error.message : 'PLIP request failed'
  return detail.startsWith('Set HELIX_PLIP')
    ? 'PLIP is not configured for this session. Set HELIX_PLIP to the full path of your separately installed PLIP executable, then restart Helix Core.'
    : detail
}

function receptorPoint(row: PlipRow): Vector | undefined {
  const attributes = Object.fromEntries(row.attributes)
  if (row.kind === 'metal_complex' && !attributes.location?.startsWith('protein.')) return
  return row.coordinates.find(([name]) => name === (row.kind === 'metal_complex' ? 'targetcoo' : 'protcoo'))?.[1]
}

export default function ProjectPlipContacts({ project, run, attempt, ordinal }: {
  project: string; run: string; attempt: string; ordinal: number
}) {
  const [report, setReport] = useState<PlipReport | null>(null)
  const [loading, setLoading] = useState(true)
  const [pending, setPending] = useState('')
  const [problem, setProblem] = useState('')
  const [reload, setReload] = useState(0)
  const [kind, setKind] = useState<string>(classes[0][0])
  const [chosenSite, setChosenSite] = useState('')
  const [focused, setFocused] = useState<Vector>()
  const [files, setFiles] = useState<[string, string]>()
  const [viewerError, setViewerError] = useState('')
  const operation = useRef<AbortController | null>(null)
  const referenceInput = useRef<HTMLInputElement>(null)
  const validReport = report?.pose.attempt_id === attempt && report.pose.source_ordinal === ordinal ? report : null
  const version = validReport?.report.version
  const choices = validReport?.sites ?? []
  const selected = choices.find((item) => item.report.site === chosenSite) ?? choices[0]
  const site = selected?.report.site ?? validReport?.report.site

  useEffect(() => {
    const controller = new AbortController()
    api.loadPlipContacts(project, { attempt_id: attempt, source_ordinal: ordinal }, controller.signal)
      .then((result) => { if (!controller.signal.aborted) setReport(result) })
      .catch((error) => { if (!controller.signal.aborted) setProblem(message(error)) })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => { controller.abort(); operation.current?.abort() }
  }, [project, attempt, ordinal, reload])

  useEffect(() => {
    if (!version) return
    const controller = new AbortController()
    api.readPoseCoordinates(project, { attempt_id: attempt, source_ordinal: ordinal }, controller.signal)
      .then((coordinates) => { if (!controller.signal.aborted) setFiles(coordinates) })
      .catch((error) => { if (!controller.signal.aborted) setViewerError(message(error)) })
    return () => controller.abort()
  }, [project, attempt, ordinal, version])

  async function analyze() {
    const controller = new AbortController()
    operation.current = controller
    setProblem('')
    setPending('Assessing this pose with PLIP…')
    try {
      const result = await api.analyzePlipContacts(project, { attempt_id: attempt, source_ordinal: ordinal }, controller.signal)
      if (!controller.signal.aborted) setReport(result)
    } catch (error) { if (!controller.signal.aborted) setProblem(message(error)) }
    finally { if (!controller.signal.aborted) setPending('') }
  }

  async function download(scope: typeof exportsByScope[number][0]) {
    if (!site) return
    setPending('Preparing PLIP CSV…')
    setProblem('')
    try {
      await api.exportPlipContacts(project, run, scope, { attempt_id: attempt, ordinal: String(ordinal), site, kind })
    } catch (error) { setProblem(message(error)) }
    finally { setPending('') }
  }

  async function attachReference(file: File) {
    const controller = new AbortController()
    operation.current = controller
    setProblem('')
    setPending('Checking retained-site reference…')
    try {
      const result = await api.attachPlipReference(project, { attempt_id: attempt, source_ordinal: ordinal }, file, controller.signal)
      if (!controller.signal.aborted) setReport(result)
    } catch (error) { if (!controller.signal.aborted) setProblem(message(error)) }
    finally { if (!controller.signal.aborted) setPending('') }
  }

  const rows = (selected?.report ?? validReport?.report)?.contacts.filter((row) => row.kind === kind) ?? []
  const label = classes.find(([id]) => id === kind)?.[1]
  const reason = (selected?.unmet_prerequisites ?? validReport?.unmet_prerequisites)?.find(([id]) => id === kind)?.[1]
  return <>
    <p className={p.muted}>Pose {ordinal}{validReport ? ` · MODEL ${validReport.model_serial}` : ''} · {version ? `PLIP ${version}` : 'External PLIP'} (experimental). Separate from Helix distance rules.</p>
    {problem && <Alert message={problem} />}
    {(loading || pending) && <p role="status" className={p.muted}>{pending || 'Loading saved PLIP report…'}</p>}
    {loading && <TableSkeleton rows={2} cols={3} />}
    {!loading && !validReport && <>
      <p className={p.muted}>{problem ? 'No result loaded for this pose.' : 'No PLIP report saved for this exact pose.'} Analysis requires a separately installed PLIP 3.0.1 and a compatible saved Vina pose. Saved reports reopen without PLIP.</p>
      <div className={p.actions}>
        <button className={s.btnPrimary} disabled={!!pending} onClick={() => void analyze()}>Analyze with PLIP</button>
        {problem && <button className={s.btnSecondary} disabled={!!pending} onClick={() => {
          setProblem(''); setLoading(true); setReload((value) => value + 1)
        }}>Reload PLIP Report</button>}
      </div>
    </>}
    {validReport && <>
      {choices.length > 1 ? <div className={s.formGroup}>
        <label htmlFor="project-plip-site" className={s.label}>Interaction site</label>
        <select id="project-plip-site" className={s.input} value={site} disabled={!!pending} onChange={(event) => {
          const next = choices.find((item) => item.report.site === event.target.value)
          if (!next) return
          setChosenSite(next.report.site)
          setFocused(undefined)
          setKind(next.report.contacts.some((row) => row.kind === kind) ? kind
            : classes.find(([id]) => next.report.contacts.some((row) => row.kind === id))?.[0] ?? classes[0][0])
        }}>
          {choices.map((item) => <option key={item.report.site} value={item.report.site}>
            {item.origin === 'docked_pose' ? 'Docked ligand' : 'Retained site'} · {item.report.site}
          </option>)}
        </select>
      </div> : <p className={p.muted}>Selected ligand site: <strong>{site}</strong>.</p>}
      <p className={p.muted}>PLIP uses the saved input without adding hydrogens. To annotate a residue, switch to Helix distance rules.</p>
      {!!validReport.unavailable_sites?.length && <details>
        <summary>Sites not available for review ({validReport.unavailable_sites.length})</summary>
        <ul className={p.muted}>{validReport.unavailable_sites.map(([id, reason]) => <li key={id}>{id} — {reason}</li>)}</ul>
        <p className={p.muted}>For a retained ligand, add its original single-molecule 3D SDF in the same coordinate frame, with explicit bond orders. This does not change docking inputs or scores.</p>
        <input type="file" accept=".sdf" ref={referenceInput} hidden onChange={(event) => {
          const file = event.target.files?.[0]
          event.target.value = ''
          if (file) void attachReference(file)
        }} />
        <button type="button" className={s.btnSecondary} disabled={!!pending}
          onClick={() => referenceInput.current?.click()}>Add Retained-Site Reference</button>
      </details>}
      <div className={p.actions} role="group" aria-label="PLIP contact type">
        {classes.map(([id, name]) => <button type="button" key={id} aria-pressed={kind === id}
          className={kind === id ? s.btnPrimary : s.btnSecondary}
          onClick={() => { setKind(id); setFocused(undefined) }}>{name}</button>)}
      </div>
      {rows.length > 0 ? <div className={s.tableScroll}><table className={s.table} aria-label={`PLIP ${label} contacts`}>
        <thead><tr><th scope="col">Residue</th><th scope="col">PLIP metrics</th><th scope="col">Viewer</th></tr></thead>
        <tbody>{rows.map((row) => {
          const attributes = Object.fromEntries(row.attributes)
          const residue = `${attributes.restype} ${attributes.resnr}${attributes.reschain ? ` · Chain ${attributes.reschain}` : ''}`
          const point = receptorPoint(row)
          return <tr key={row.source_id}><td>{residue}</td>
            <td>{row.metrics.map(([name, value]) => {
              const [metric, unit] = metrics[name] ?? [name, '']
              return <div key={name}>{metric}: {value.toFixed(2)}{unit ? ` ${unit}` : ''}</div>
            })}</td>
            <td>{point ? <button className={`${s.btnSecondary} ${s.btnSmall}`} disabled={!files}
              onClick={() => setFocused([...point])}>Focus {residue}</button> : 'No receptor endpoint'}</td>
          </tr>
        })}</tbody>
      </table></div> : <p className={p.muted} role="status">{reason ? `Not assessed: ${reason}`
        : validReport.unverified_classes.includes(kind) ? `${label} coverage has not been verified for saved Helix poses.`
          : `No ${label} contacts reported at this site.`}</p>}
      <div className={p.actions}>
        {exportsByScope.map(([scope, name]) => <button key={scope} className={s.btnSecondary} disabled={!!pending}
          onClick={() => void download(scope)}>{name}</button>)}
      </div>
      <p className={p.muted}>Table and site exports use the selected site. Best and all poses include every verified site. Unassessed poses are listed separately from poses with no reported contacts.</p>
      {viewerError && <Alert message={viewerError} />}
      {files && <StructureViewer data={files[0]} overlayData={files[1]} format="pdbqt" overlayFormat="pdbqt"
        label={`Pose ${ordinal} · ${site} · receptor + ligand`} focusPoint={focused ?? (choices.length > 1 ? selected?.center : undefined)} />}
    </>}
  </>
}
