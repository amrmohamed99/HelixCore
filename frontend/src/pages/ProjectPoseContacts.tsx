import { useEffect, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { Alert, TableSkeleton } from '@/components/shared'
import StructureViewer from '@/components/shared/StructureViewer'
import * as api from '@/lib/portableProjects'
import ProjectPlipContacts from './ProjectPlipContacts'
import type { ContactNote, ContactReport, Vector } from '@/lib/portableProjects'
import s from '@/styles/shared.module.css'
import p from './ProjectRun.module.css'

const classes = ['H-bond', 'Hydrophobic', 'Salt bridge'] as const

export default function ProjectPoseContacts() {
  const [params] = useSearchParams()
  const project = params.get('project') ?? ''
  const run = params.get('run') ?? ''
  const attempt = params.get('attempt') ?? ''
  const ordinal = Number(params.get('pose'))
  const source = `${project}/${attempt}/${ordinal}`
  const routeValid = !!(project && run && attempt && Number.isInteger(ordinal) && ordinal > 0)
  const [report, setReport] = useState<{source: string; data: ContactReport | null} | null>(null)
  const [selection, setSelection] = useState<{source: string; site: string; kind: typeof classes[number]}>({ source: '', site: '', kind: classes[0] })
  const [focused, setFocused] = useState<{source: string; coordinates: Vector} | null>(null)
  const [notes, setNotes] = useState<{source: string; data: ContactNote[]} | null>(null)
  const [draftNote, setDraftNote] = useState<{source: string; site: string; record: number; residue: string; note: string} | null>(null)
  const [files, setFiles] = useState<{source: string; data?: [string, string]; error?: string} | null>(null)
  const [pending, setPending] = useState('')
  const [error, setError] = useState<{source: string; message: string} | null>(null)
  const [reload, setReload] = useState(0)
  const [method, setMethod] = useState<'helix' | 'plip'>('helix')
  const heading = useRef<HTMLHeadingElement>(null)
  const operation = useRef<AbortController | null>(null)
  const data = report?.source === source ? report.data : null
  const version = data?.receptor_version_id
  const chosen = selection.source === source ? selection : null
  const site = data?.sites.find(({site_id}) => site_id === chosen?.site) ?? data?.sites[0]
  const kind = chosen?.kind ?? classes[0]

  useEffect(() => {
    if (!routeValid) return
    heading.current?.focus()
    const controller = new AbortController()
    api.loadContacts(project, { attempt_id: attempt, source_ordinal: ordinal }, controller.signal)
      .then((data) => { if (!controller.signal.aborted) setReport({ source, data }) })
      .catch((err: Error) => { if (!controller.signal.aborted) setError({ source, message: err.message }) })
    return () => { controller.abort(); operation.current?.abort() }
  }, [source, project, attempt, ordinal, routeValid, reload])

  useEffect(() => {
    if (!version) return
    const controller = new AbortController()
    api.readPoseCoordinates(project, { attempt_id: attempt, source_ordinal: ordinal }, controller.signal).then((data) => {
      if (!controller.signal.aborted) setFiles({ source, data })
    }).catch((err: Error) => {
      if (!controller.signal.aborted) setFiles({ source, error: err.message })
    })
    api.loadContactNotes(project, { attempt_id: attempt, source_ordinal: ordinal }, controller.signal)
      .then((data) => { if (!controller.signal.aborted) setNotes({ source, data }) })
      .catch((err: Error) => { if (!controller.signal.aborted) setError({ source, message: err.message }) })
    return () => controller.abort()
  }, [source, version, project, attempt, ordinal])

  if (!routeValid) return null
  async function analyze() {
    const controller = new AbortController()
    operation.current = controller
    setError(null)
    setPending('Assessing contacts…')
    try {
      const data = await api.analyzeContacts(project, { attempt_id: attempt, source_ordinal: ordinal }, controller.signal)
      if (!controller.signal.aborted) setReport({ source, data })
    } catch (err) {
      if (!controller.signal.aborted) setError({ source, message: err instanceof Error ? err.message : 'Contact analysis failed' })
    } finally { setPending('') }
  }
  async function exportScope(scope: 'table' | 'site' | 'best' | 'all') {
    setPending('Preparing CSV…')
    setError(null)
    try {
      await api.exportContacts(project, run, scope, site ? {
        attempt_id: attempt, ordinal: String(ordinal), site_id: site.site_id, kind,
      } : {})
    } catch (err) { setError({ source, message: err instanceof Error ? err.message : 'Contact export failed' }) }
    finally { setPending('') }
  }
  const currentFiles = files?.source === source ? files : null
  const rows = site?.contacts.filter((row) => row.kind === kind) ?? []
  const noteRows = (notes?.source === source ? notes.data : []).filter((row) => row.site_id === site?.site_id)
  return <section className={`${s.card} ${p.section}`} aria-labelledby="project-contact-heading">
    <div className={p.header}>
      <h2 className={`${s.cardTitle} ${p.heading}`} ref={heading} tabIndex={-1} id="project-contact-heading">Project Pose Contacts</h2>
      <Link className={s.btnSecondary} to={`/results?${params}`}>Back to Pose Review</Link>
    </div>
    <details>
      <summary className={p.summary}>Advanced · Contact method{method === 'plip' ? ' (PLIP)' : ''}</summary>
      <label className={s.formGroup}>
        <span className={s.label}>Contact method</span>
        <select className={s.input} value={method} onChange={(event) => setMethod(event.target.value === 'plip' ? 'plip' : 'helix')}>
          <option value="helix">Helix distance rules v1</option>
          <option value="plip">PLIP · external, experimental</option>
        </select>
      </label>
    </details>
    {method === 'plip' ? <ProjectPlipContacts key={source} project={project} run={run} attempt={attempt} ordinal={ordinal} /> : <>
    <p className={p.muted}>Pose {ordinal}{data ? ` · MODEL ${data.model_serial}` : ''} · Helix distance rules v1. Metal and π contacts are not assessed by this method.</p>
    {error?.source === source && <Alert message={error.message} />}
    {!data && (report?.source === source || error?.source === source) && <div className={p.actions}>
      <p className={p.muted}>No saved analysis for this exact pose.</p>
      <button className={s.btnPrimary} disabled={!!pending} onClick={() => void analyze()}>Analyze Project Pose</button>
      {error?.source === source && <button className={s.btnSecondary} disabled={!!pending} onClick={() => {
        setError(null); setReload((value) => value + 1)
      }}>Reload Report</button>}
    </div>}
    {pending && <p role="status" className={p.muted}>{pending}</p>}
    {report?.source !== source && error?.source !== source && <TableSkeleton rows={2} cols={4} />}
    {data && site && <>
      <label className={s.formGroup}>
        <span className={s.label}>Contact site (receptor chain)</span>
        <select className={s.input} value={site.site_id} onChange={(event) => {
          setFocused(null); setDraftNote(null); setSelection({ source, site: event.target.value, kind })
        }}>{data.sites.map((entry) => <option key={entry.site_id} value={entry.site_id}>
          {entry.chain ? `Chain ${entry.chain}` : 'Unlabelled chain'} · {entry.contacts.length} contacts · {entry.site_id.slice(0, 8)}
        </option>)}</select>
      </label>
      <div className={p.actions} aria-label="Contact type">
        {classes.map((value) => <button type="button" key={value} aria-pressed={kind === value}
          className={kind === value ? s.btnPrimary : s.btnSecondary}
          onClick={() => { setFocused(null); setSelection({ source, site: site.site_id, kind: value }) }}>{value}</button>)}
      </div>
      {rows.length ? <div className={s.tableScroll}><table className={s.table} aria-label="Project contact table">
        <thead><tr><th>Residue</th><th>Receptor atom</th><th>Ligand atom</th><th>Distance (Å)</th><th>Viewer</th></tr></thead>
        <tbody>{rows.map((row) => <tr key={`${row.receptor_record}:${row.ligand_record}`}>
          <td>{row.residue}</td><td>{row.receptor_atom}</td><td>{row.ligand_atom}</td><td>{row.distance_angstrom.toFixed(3)}</td>
          <td><div className={p.actions}><button className={`${s.btnSecondary} ${s.btnSmall}`} disabled={!currentFiles?.data}
            onClick={() => setFocused({ source, coordinates: [...row.receptor_xyz] })}>Focus {row.residue}</button>
            <button className={`${s.btnSecondary} ${s.btnSmall}`} disabled={notes?.source !== source}
              onClick={() => setDraftNote({ source, site: site.site_id, record: row.receptor_record, residue: row.residue,
                note: noteRows.find((item) => item.receptor_record === row.receptor_record)?.note ?? '',
              })}>Annotate {row.residue}</button></div></td>
        </tr>)}</tbody>
      </table></div> : <p className={p.muted}>No {kind.toLowerCase()} contacts detected in this assessed chain.</p>}
      {draftNote?.source === source && <form className={p.section} onSubmit={async (event) => {
        event.preventDefault()
        setPending('Saving annotation…'); setError(null)
        try {
          const data = await api.saveContactNote(project, { attempt_id: attempt, source_ordinal: ordinal }, {
            site_id: draftNote.site, receptor_record: draftNote.record, note: draftNote.note,
          })
          setNotes({ source, data }); setDraftNote(null)
        } catch (err) { setError({ source, message: err instanceof Error ? err.message : 'Annotation save failed' }) }
        finally { setPending('') }
      }}>
        <label className={s.formGroup}><span className={s.label}>Active-site annotation · {draftNote.residue}</span>
          <input autoFocus className={s.input} value={draftNote.note} maxLength={300} disabled={!!pending}
            onChange={(event) => setDraftNote({ ...draftNote, note: event.target.value })} />
        </label>
        <p className={p.muted}>Review notes do not change docking restraints or scores. Save a blank note to remove it.</p>
        <div className={p.actions}>
          <button className={s.btnPrimary} disabled={!!pending}>Save Annotation</button>
          <button type="button" className={s.btnSecondary} disabled={!!pending} onClick={() => setDraftNote(null)}>Cancel</button>
        </div>
      </form>}
      {noteRows.length > 0 && <ul aria-label="Saved site annotations">
        {noteRows.map((item) => <li key={item.receptor_record}>{site.contacts.find((row) => row.receptor_record === item.receptor_record)?.residue}: {item.note}</li>)}
      </ul>}
      <div className={p.actions}>
        <button className={s.btnSecondary} disabled={!!pending} onClick={() => void exportScope('table')}>Export Current Table</button>
        <button className={s.btnSecondary} disabled={!!pending} onClick={() => void exportScope('site')}>Export Site Tables</button>
        <button className={s.btnSecondary} disabled={!!pending} onClick={() => void exportScope('best')}>Export Best Poses Contacts</button>
        <button className={s.btnSecondary} disabled={!!pending} onClick={() => void exportScope('all')}>Export All Poses Contacts</button>
      </div>
      <p className={p.muted}>Run exports include saved analyses. Unassessed poses are listed as not assessed, not as having zero contacts.</p>
      {currentFiles?.error && <Alert message={currentFiles.error} />}
      {currentFiles?.data && <StructureViewer key={source} data={currentFiles.data[0]} overlayData={currentFiles.data[1]}
        format="pdbqt" overlayFormat="pdbqt" label={`Pose ${ordinal} · receptor + ligand`}
        focusPoint={focused?.source === source ? focused.coordinates : undefined} />}
    </>}
    </>}
  </section>
}
