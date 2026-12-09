import { useEffect, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { Alert, TableSkeleton } from '@/components/shared'
import StructureViewer from '@/components/shared/StructureViewer'
import { useProjectRun } from '@/hooks/useProjectRun'
import { downloadCSV } from '@/lib/export'
import * as api from '@/lib/portableProjects'
import type { Pose } from '@/lib/portableProjects'
import s from '@/styles/shared.module.css'
import p from './ProjectRun.module.css'

export default function ProjectPoseReview() {
  const [params, setParams] = useSearchParams()
  const project = params.get('project') ?? ''
  const run = params.get('run') ?? ''
  const pairId = params.get('pair') ?? ''
  const attemptId = params.get('attempt') ?? ''
  const ordinal = Number(params.get('pose') || 0)
  const [revision, setRevision] = useState(0)
  const result = useProjectRun(project, run, revision)
  const state = result?.data
  const pair = state?.plan.pairs.find((row) => row.job_id === pairId)
  const compatible = state?.attempts.filter((row) => row.job_id === pairId) ?? []
  const attempt = attemptId ? compatible.find((row) => row.attempt_id === attemptId) : compatible[compatible.length - 1]
  const [mode, setMode] = useState<'pair' | 'all' | 'best'>('pair')
  const [sort, setSort] = useState<'source' | 'score'>('source')
  const [files, setFiles] = useState<{key: string; data?: [string, string]; error?: string} | null>(null)
  const [exportError, setExportError] = useState('')
  const [exporting, setExporting] = useState(false)
  const heading = useRef<HTMLHeadingElement>(null)
  const selected = ordinal ? attempt?.poses.find((pose) => pose.key.source_ordinal === ordinal) : attempt?.poses[0]
  const receptorId = pair?.receptor_version_id
  const flexible = !!state?.plan.grids.find(grid => grid.revision_id === pair?.grid_revision_id)?.flexible_input
  const selectedAttempt = selected?.key.attempt_id
  const selectedOrdinal = selected?.key.source_ordinal
  const fileKey = `${project}/${receptorId}/${selectedAttempt}/${selectedOrdinal}`
  const current = files?.key === fileKey ? files : null

  useEffect(() => { if (project && run) heading.current?.focus() }, [project, run])
  useEffect(() => {
    if (!project || !receptorId || !selectedAttempt || !selectedOrdinal) return
    const controller = new AbortController()
    api.readPoseCoordinates(project, { attempt_id: selectedAttempt, source_ordinal: selectedOrdinal }, controller.signal).then((data) => {
      if (!controller.signal.aborted) setFiles({ key: fileKey, data })
    }).catch((error: Error) => {
      if (!controller.signal.aborted) setFiles({ key: fileKey, error: error.message })
    })
    return () => controller.abort()
  }, [project, receptorId, selectedAttempt, selectedOrdinal, fileKey])

  if (!project || !run) return null
  const latest = state ? api.latestAttempts(state) : new Map()
  const rows = (mode === 'pair' ? (pair ? [pair] : []) : state?.plan.pairs ?? []).flatMap((row) => {
    const poses: Pose[] = (mode === 'pair' ? attempt : latest.get(row.job_id))?.poses ?? []
    const scoped = mode === 'best' ? [...poses].sort((a, b) => a.score_kcal_mol - b.score_kcal_mol).slice(0, 1) : poses
    return scoped.map((pose) => ({ pair: row, pose }))
  })
  if (sort === 'score') rows.sort((a, b) => a.pose.score_kcal_mol - b.pose.score_kcal_mol)
  const choose = (key: Pose['key'], job: string) => {
    setExportError('')
    setParams({ project, run, pair: job, attempt: key.attempt_id, pose: String(key.source_ordinal) })
  }
  const labels = state?.structure_labels ?? {}
  const scoreLabel = api.scoringLabel(state?.plan.profile.scoring ?? 'vina')
  const standalone = state?.plan.profile.scoring === 'autodock4'
  const displayName = (id: string) => Object.values(labels).filter((name) => name === labels[id]).length > 1
    ? `${labels[id]} · ${id.slice(0, 6)}` : labels[id] || id.slice(0, 6)
  const csvName = (id: string) => {
    const name = displayName(id)
    return /^[\s]*[=+@-]/.test(name) ? `'${name}` : name
  }
  return <section className={`${s.card} ${p.section}`} aria-labelledby="project-poses-heading">
    <div className={p.header}>
      <h2 ref={heading} tabIndex={-1} id="project-poses-heading" className={`${s.cardTitle} ${p.heading}`}>Project Pose Review</h2>
      <Link className={s.btnSecondary} to={`/docking?${new URLSearchParams({ project, run })}`}>Back to Pair Queue</Link>
    </div>
    {!result && <TableSkeleton rows={3} cols={4} />}
    {result?.error && <><Alert message={result.error} /><div><button className={s.btnSecondary}
      onClick={() => setRevision((value) => value + 1)}>Reload Run</button></div></>}
    {state && <>
      <p className={p.muted}>{pair
        ? `${displayName(pair.receptor_version_id)} × ${displayName(pair.ligand_version_id)} · attempt ${attempt?.ordinal ?? '—'}`
        : 'No pair selected. Switch to Best per Pair or All Poses to browse this run.'}</p>
      {compatible.length > 1 && <label className={s.formGroup}>
        <span className={s.label}>Attempt history</span>
        <select className={s.input} value={attempt?.attempt_id ?? ''} onChange={(event) =>
          setParams({ project, run, pair: pairId, attempt: event.target.value })}>
          {compatible.map((item) => <option key={item.attempt_id} value={item.attempt_id}>{item.ordinal} · {item.status}</option>)}
        </select>
      </label>}
      <div className={p.actions}>
        <label className={p.axis}><span className={s.label}>Pose scope</span><select className={s.input} value={mode}
          onChange={(event) => setMode(event.target.value as typeof mode)}>
          <option value="pair">Selected Pair</option><option value="best">Best per Pair</option><option value="all">All Poses</option>
        </select></label>
        <label className={p.axis}><span className={s.label}>Sort poses</span><select className={s.input} value={sort}
          onChange={(event) => setSort(event.target.value as typeof sort)}>
          <option value="source">Source Order</option><option value="score">{scoreLabel} Score</option>
        </select></label>
        <button className={s.btnSecondary} disabled={!rows.length} onClick={() => downloadCSV(
          ['Receptor', 'Ligand', 'Job ID', 'Attempt ID', 'Source ordinal', 'MODEL', `${scoreLabel} score (kcal/mol)`,
            ...(standalone ? ['AutoDock run'] : ['RMSD lower (Å)', 'RMSD upper (Å)'])],
          rows.map(({ pair, pose }) => [csvName(pair.receptor_version_id), csvName(pair.ligand_version_id), pair.job_id,
            pose.key.attempt_id, pose.key.source_ordinal, pose.model_serial, pose.score_kcal_mol,
            ...(standalone ? [pose.native_run] : [pose.rmsd_lower_angstrom, pose.rmsd_upper_angstrom])]),
          'helix-pose-scores.csv',
        )}>Export Pose Table</button>
      </div>
      <p className={p.muted}>{scoreLabel} scores are model estimates, not measured affinities. Compare scores only within the same scoring profile. {standalone
        ? 'AutoDock run numbers come from the docking log; Vina RMSD bounds do not apply.'
        : "RMSD bounds are relative to the engine's top pose."}</p>
      {!rows.length && <p role="status" className={p.muted}>No reviewable poses in this scope. Only successful attempts contain poses.</p>}
      {rows.length > 0 && <div className={s.tableScroll}><table className={s.table} aria-label="Project poses">
        <thead><tr><th>Pair</th><th>Pose</th><th>{scoreLabel} score (kcal/mol)</th><th>{standalone ? 'AutoDock run' : 'RMSD bounds (Å)'}</th><th>Action</th></tr></thead>
        <tbody>{rows.map(({ pair: row, pose }) => {
          const isSelected = pose.key.attempt_id === selectedAttempt && pose.key.source_ordinal === selectedOrdinal
          return <tr key={`${pose.key.attempt_id}/${pose.key.source_ordinal}`}>
            <td>{displayName(row.receptor_version_id)} × {displayName(row.ligand_version_id)}</td>
            <td>{pose.key.source_ordinal} · MODEL {pose.model_serial}</td>
            <td>{pose.score_kcal_mol.toFixed(3)}</td>
            <td>{standalone ? pose.native_run ?? '—' : pose.rmsd_lower_angstrom != null && pose.rmsd_upper_angstrom != null
              ? `${pose.rmsd_lower_angstrom.toFixed(3)} – ${pose.rmsd_upper_angstrom.toFixed(3)}` : '—'}</td>
            <td><button className={`${s.btnSecondary} ${s.btnSmall} ${isSelected ? p.selected : ''}`}
              aria-pressed={isSelected} aria-label={`Review pose ${pose.key.source_ordinal}`}
              onClick={() => choose(pose.key, row.job_id)}>Review</button></td>
          </tr>
        })}</tbody>
      </table></div>}
      {selected && <div className={p.section}>
        <div className={p.header}>
          <h3 className={`${s.cardTitle} ${p.heading}`}>Pose {selected.key.source_ordinal} · MODEL {selected.model_serial}</h3>
          <div className={p.actions}>
          <Link className={s.btnSecondary} to={`/interactions?${new URLSearchParams({
            project, run, pair: pairId, attempt: selected.key.attempt_id, pose: String(selected.key.source_ordinal),
          })}`}>Inspect Contacts</Link>
          <button className={s.btnSecondary} disabled={exporting} onClick={async () => {
            setExporting(true); setExportError('')
            try { await api.downloadAllAttemptPoses(project, selected.key.attempt_id) }
            catch (err) { setExportError(err instanceof Error ? err.message : 'Pose export failed') }
            finally { setExporting(false) }
          }}>Export All Attempt Poses</button>
          <button className={s.btnSecondary} title="Coordinate-only PDB; no charges or bond orders" disabled={exporting} onClick={async () => {
            setExporting(true); setExportError('')
            try { await api.downloadComplex(project, selected.key.attempt_id, selected.key.source_ordinal) }
            catch (err) { setExportError(err instanceof Error ? err.message : 'Complex export failed') }
            finally { setExporting(false) }
          }}>Export Complex PDB</button>
          <button className={s.btnSecondary} disabled={exporting} onClick={async () => {
            setExporting(true); setExportError('')
            try { await api.downloadPose(project, selected.key.attempt_id, selected.key.source_ordinal) }
            catch (err) { setExportError(err instanceof Error ? err.message : 'Pose export failed') }
            finally { setExporting(false) }
          }}>{exporting ? 'Exporting…' : 'Export Selected PDBQT'}</button>
          </div>
        </div>
        <p className={p.muted}>{flexible ? 'The view separates the docked ligand from the moving receptor side chains. Raw PDBQT keeps both in the original engine model.'
          : standalone ? 'Selected PDBQT contains the pose records extracted from the AutoDock log.'
          : 'Selected PDBQT is the original pose.'} Complex PDB is a coordinate-only conversion of the receptor and that pose.
          For coordinates from the live view, use Advanced · Coordinate export below.</p>
        {exportError && <Alert message={exportError} onDismiss={() => setExportError('')} />}
        {current?.error && <Alert message={current.error} />}
        {!current && <p role="status" className={p.muted}>Loading receptor and selected pose…</p>}
        {current?.data && <StructureViewer key={fileKey} data={current.data[0]} overlayData={current.data[1]} format="pdbqt"
          overlayFormat="pdbqt" label={`Pose ${selected.key.source_ordinal} · receptor + ligand`}
          projectScenes={project}
          coordinateContext={receptorId && pair ? { kind: 'project-pose', run, pair: pairId, attempt: selected.key.attempt_id,
            poseOrdinal: selected.key.source_ordinal, modelSerial: selected.model_serial, receptorVersion: receptorId,
            ligandVersion: pair.ligand_version_id } : undefined} />}
      </div>}
      {ordinal > 0 && !selected && <Alert message="The requested pose is not present in this exact attempt." />}
    </>}
  </section>
}
