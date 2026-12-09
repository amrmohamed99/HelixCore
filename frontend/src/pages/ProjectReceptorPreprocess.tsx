import { useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { Alert } from '@/components/shared'
import {
  downloadReceptorTransform, listReceptorTransforms, PQR_FORCE_FIELDS, saveReceptorTransform, structureVersion,
} from '@/lib/portableProjects'
import type { FixerProfile, PqrProfile, ReceptorTransform, ReceptorTransformProfile } from '@/lib/portableProjects'
import s from '@/styles/shared.module.css'
import p from './PortableProjects.module.css'

type Catalog = Awaited<ReturnType<typeof listReceptorTransforms>>
type Method = ReceptorTransformProfile['method']
const names: Record<Method, string> = { pdbfixer: 'Repair structure · PDBFixer', pdb2pqr: 'Assign charge and radius · PDB2PQR' }
const fixerDefaults: FixerProfile = { method: 'pdbfixer', replace_nonstandard: true, heterogens: 'none',
  add_heavy: true, add_hydrogens: true, ph: 7 }
const pqrDefaults: PqrProfile = { method: 'pdb2pqr', force_field: 'PARSE', propka: true, ph: 7, debump: true,
  optimize_hydrogens: true, drop_water: true, neutral_n: false, neutral_c: false }

export default function ProjectReceptorPreprocess({ projectId, receptor, unavailable, onBusy }: {
  projectId: string; receptor: string; unavailable: boolean; onBusy: (busy: boolean) => void
}) {
  const [catalog, setCatalog] = useState<Catalog | null>(null)
  const [method, setMethod] = useState<Method | ''>('')
  const [fixer, setFixer] = useState(fixerDefaults)
  const [pqr, setPqr] = useState(pqrDefaults)
  const [fixerPh, setFixerPh] = useState('7')
  const [pqrPh, setPqrPh] = useState('7')
  const [pending, setPending] = useState('')
  const [error, setError] = useState('')
  const resultHeading = useRef<HTMLHeadingElement>(null)
  const catalogLoading = useRef(false)
  const disabled = unavailable || !!pending
  const hasPh = method === 'pdbfixer' ? fixer.add_hydrogens : method === 'pdb2pqr' && pqr.propka
  const phText = method === 'pdbfixer' ? fixerPh : pqrPh
  const ph = hasPh ? Number(phText) : 7
  const valid = !hasPh || (!!phText.trim() && Number.isFinite(ph) && ph >= 0 && ph <= 14)
  const outputs = catalog?.outputs ?? []

  async function load() {
    if (catalogLoading.current) return
    catalogLoading.current = true
    setPending('Checking available preprocessing tools…')
    setError('')
    try { setCatalog(await listReceptorTransforms(projectId, receptor)) }
    catch (err) { setError(err instanceof Error ? err.message : 'Could not check preprocessing tools.') }
    finally { catalogLoading.current = false; setPending('') }
  }

  async function run() {
    if (!catalog || !method || !catalog.available[method] || !valid || disabled) return
    const profile = method === 'pdbfixer' ? { ...fixer, ph } : { ...pqr, ph }
    setPending(method === 'pdbfixer' ? 'Repairing the receptor copy…' : 'Assigning charges and radii…')
    onBusy(true)
    setError('')
    try {
      const row = await saveReceptorTransform(projectId, receptor, profile)
      setCatalog(current => current && ({ ...current, outputs: [...current.outputs, row] }))
      requestAnimationFrame(() => {
        resultHeading.current?.focus({ preventScroll: true })
        resultHeading.current?.scrollIntoView({ block: 'center' })
      })
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not preprocess the receptor.')
    } finally { setPending(''); onBusy(false) }
  }

  async function download(row: ReceptorTransform) {
    try { await downloadReceptorTransform(projectId, receptor, row) }
    catch (err) { setError(err instanceof Error ? err.message : 'Could not download this output.') }
  }

  const checkbox = (label: string, checked: boolean, change: (checked: boolean) => void) =>
    <label><input type="checkbox" checked={checked} disabled={disabled}
      onChange={event => change(event.target.checked)} /> {label}</label>

  return <details className={p.details} onToggle={event => {
    if (event.currentTarget.open && !catalog && !error) void load()
  }}>
    <summary>Advanced · Preprocess a project copy</summary>
    <div className={p.details} role="region" aria-label="Preprocess a project copy">
      <p className={p.description}>Optional preprocessing leaves the source PDB and the usual Meeko docking preparation unchanged.</p>
      {pending && <p role="status" className={p.status}>{pending}</p>}
      {error && <Alert message={error} onDismiss={() => setError('')} />}
      {!catalog && !pending && <div className={s.actions}>
        <button type="button" className={s.btnSecondary} onClick={() => void load()}>Check Tools</button>
      </div>}
      {catalog && !catalog.available.pdbfixer && !catalog.available.pdb2pqr &&
        <p className={p.description}>Neither optional tool is available in this installation. Existing outputs can still be downloaded.</p>}
      {catalog && (catalog.available.pdbfixer || catalog.available.pdb2pqr) && <>
        <div className={s.formGroup}>
          <label className={s.label} htmlFor="project-preprocess-method">Method</label>
          <select className={s.select} id="project-preprocess-method" value={method} disabled={disabled}
            onChange={event => { setMethod(event.target.value as Method | ''); setError('') }}>
            <option value="">Choose a method</option>
            {(Object.keys(names) as Method[]).map(key =>
              <option key={key} value={key} disabled={!catalog.available[key]}>
                {names[key]}{catalog.available[key] ? '' : ' (unavailable)'}
              </option>)}
          </select>
        </div>
        {method === 'pdbfixer' && <>
          <p className={p.description}>Save a repaired PDB for review or a separate Meeko run. Missing sequence segments are not reconstructed, and external residue definitions are not downloaded.</p>
          <div className={s.formGroup}>
            <label className={s.label} htmlFor="project-fixer-heterogens">Non-protein records</label>
            <select className={s.select} id="project-fixer-heterogens" value={fixer.heterogens} disabled={disabled}
              onChange={event => setFixer({ ...fixer, heterogens: event.target.value as FixerProfile['heterogens'] })}>
              <option value="none">Remove water and other heterogens</option>
              <option value="water">Keep water only</option>
              <option value="keep">Keep all heterogens</option>
            </select>
          </div>
          <div className={`${s.actions} ${p.actions}`}>
            {checkbox('Replace recognized nonstandard residues', fixer.replace_nonstandard, replace_nonstandard => setFixer({ ...fixer, replace_nonstandard }))}
            {checkbox('Add missing heavy atoms', fixer.add_heavy, add_heavy => setFixer({ ...fixer, add_heavy }))}
            {checkbox('Add hydrogens', fixer.add_hydrogens, add_hydrogens => setFixer({ ...fixer, add_hydrogens }))}
          </div>
        </>}
        {method === 'pdb2pqr' && <>
          <p className={p.description}>Create a PQR for electrostatics, not docking. Use a protein PDB with no heterogens other than water.</p>
          <div className={s.formGroup}>
            <label className={s.label} htmlFor="project-pqr-force">Force field</label>
            <select className={s.select} id="project-pqr-force" value={pqr.force_field} disabled={disabled}
              onChange={event => {
                const force_field = event.target.value as PqrProfile['force_field']
                setPqr({ ...pqr, force_field, neutral_n: force_field === 'PARSE' && pqr.neutral_n,
                  neutral_c: force_field === 'PARSE' && pqr.neutral_c })
              }}>
              {PQR_FORCE_FIELDS.map(field => <option key={field}>{field}</option>)}
            </select>
          </div>
          <div className={`${s.actions} ${p.actions}`}>
            {checkbox('Estimate protonation with PROPKA', pqr.propka, propka => setPqr({ ...pqr, propka }))}
            {checkbox('Resolve steric clashes', pqr.debump, debump => setPqr({ ...pqr, debump }))}
            {checkbox('Optimize hydrogen bonds', pqr.optimize_hydrogens, optimize_hydrogens => setPqr({ ...pqr, optimize_hydrogens }))}
            {checkbox('Remove water', pqr.drop_water, drop_water => setPqr({ ...pqr, drop_water }))}
            {pqr.force_field === 'PARSE' && <>
              {checkbox('Neutral N-terminus', pqr.neutral_n, neutral_n => setPqr({ ...pqr, neutral_n }))}
              {checkbox('Neutral C-terminus', pqr.neutral_c, neutral_c => setPqr({ ...pqr, neutral_c }))}
            </>}
          </div>
        </>}
        {hasPh && <div className={s.formGroup}>
          <label className={s.label} htmlFor="project-preprocess-ph">pH</label>
          <input className={s.input} id="project-preprocess-ph" type="number" min="0" max="14" step="any"
            disabled={disabled} aria-invalid={!valid} value={phText}
            onChange={event => (method === 'pdbfixer' ? setFixerPh : setPqrPh)(event.target.value)} />
          {!valid && <p className={p.description}>Enter a pH from 0 to 14.</p>}
        </div>}
        {method && <div className={`${s.actions} ${p.actions}`}>
          <button type="button" className={s.btnPrimary} disabled={disabled || !valid}
            onClick={() => void run()}>{method === 'pdbfixer' ? 'Save Repaired PDB' : 'Generate PQR'}</button>
        </div>}
      </>}
      {catalog && <div className={p.details}>
        <h3 ref={resultHeading} tabIndex={-1}>Saved preprocessing outputs</h3>
        {!outputs.length && <p className={p.description}>No preprocessing outputs saved for this receptor.</p>}
        {[...outputs].reverse().map(row => {
          const repair = row.profile.method === 'pdbfixer'
          return <div className={p.details} key={row.output_path}>
            <h3>{repair ? 'Repaired PDB' : 'Electrostatics PQR'}</h3>
            <p className={p.description}>{row.output_atoms} atom records · {repair ? 'PDBFixer' : 'PDB2PQR'} {row.tool_version}
              {row.engine_version ? ` · ${repair ? 'OpenMM' : 'PROPKA'} ${row.engine_version}` : ''}</p>
            <details>
              <summary>Effective settings</summary>
              <ul>{row.effective_arguments.map(value => <li key={value}><code>{value}</code></li>)}</ul>
            </details>
            <div className={`${s.actions} ${p.actions}`}>
              <button type="button" className={s.btnSecondary} onClick={() => void download(row)}>Download {repair ? 'PDB' : 'PQR'}</button>
              {repair && !disabled && <Link className={s.btnSecondary}
                to={`/prepare?${new URLSearchParams({ project: projectId, receptor: structureVersion(row.output_path) })}`}>Prepare Repaired Copy</Link>}
            </div>
          </div>
        })}
      </div>}
    </div>
  </details>
}
