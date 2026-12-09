import { useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { Alert } from '@/components/shared'
import { previewReceptorEdit, saveReceptorEdit, structureVersion } from '@/lib/portableProjects'
import type { ReceptorEditOptions, ReceptorEditPreview } from '@/lib/portableProjects'
import s from '@/styles/shared.module.css'
import p from './PortableProjects.module.css'

export default function ProjectReceptorEdit({ projectId, receptor, chains, unavailable, onBusy }: {
  projectId: string; receptor: string; chains: string[]; unavailable: boolean; onBusy: (busy: boolean) => void
}) {
  const [water, setWater] = useState(false)
  const [hydrogen, setHydrogen] = useState(false)
  const [chain, setChain] = useState('')
  const [codes, setCodes] = useState('')
  const [pending, setPending] = useState('')
  const [error, setError] = useState('')
  const [preview, setPreview] = useState<ReceptorEditPreview | null>(null)
  const [saved, setSaved] = useState('')
  const resultHeading = useRef<HTMLHeadingElement>(null)
  const parsed = [...new Set(codes.toUpperCase().trim().split(/[\s,]+/).filter(Boolean))].sort()
  const valid = parsed.length <= 20 && parsed.every(code => /^[A-Z0-9]{1,3}$/.test(code))
  const options: ReceptorEditOptions = { keep_chain: chain, remove_water: water, remove_explicit_hydrogens: hydrogen, remove_hetero_codes: parsed }
  const disabled = !!pending || unavailable

  function changed() { setPreview(null); setSaved(''); setError('') }
  async function run(save: boolean) {
    if (disabled || !valid) return
    setPending(save ? 'Saving edited PDB…' : 'Checking what will change…')
    onBusy(true)
    setError('')
    try {
      if (save && preview) {
        const response = await saveReceptorEdit(projectId, receptor, options, preview.preview_sha256)
        setSaved(response.edit.edited_path)
      } else {
        setSaved('')
        setPreview(await previewReceptorEdit(projectId, receptor, options))
      }
      requestAnimationFrame(() => {
        resultHeading.current?.focus({ preventScroll: true })
        resultHeading.current?.scrollIntoView({ block: 'center' })
      })
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not edit the project receptor')
    } finally { setPending(''); onBusy(false) }
  }

  return <details className={p.details}>
    <summary>Advanced · Edit a project copy</summary>
    <div className={p.details} role="region" aria-label="Edit a project copy">
      <p className={p.description}>Preview and save a separate PDB without running Meeko. These edits do not change the source or the preparation options above.</p>
      <div className={`${s.actions} ${p.actions}`}>
        <label><input type="checkbox" checked={water} disabled={disabled} onChange={event => { setWater(event.target.checked); changed() }} /> Remove water records</label>
        <label><input type="checkbox" checked={hydrogen} disabled={disabled} onChange={event => { setHydrogen(event.target.checked); changed() }} /> Remove explicit H/D atoms</label>
      </div>
      <div className={s.formGroup}>
        <label className={s.label} htmlFor="project-edit-chain">Chain to keep</label>
        <select className={s.input} id="project-edit-chain" disabled={disabled} value={chain} onChange={event => { setChain(event.target.value); changed() }}>
          <option value="">All chains</option>
          {chains.filter(value => /^[A-Za-z0-9]$/.test(value)).map(value => <option key={value}>{value}</option>)}
        </select>
      </div>
      <div className={s.formGroup}>
        <label className={s.label} htmlFor="project-edit-codes">Solvent or organic residue codes to remove</label>
        <input className={s.input} id="project-edit-codes" disabled={disabled} value={codes} maxLength={120}
          onChange={event => { setCodes(event.target.value); changed() }} placeholder="e.g. EDO, BEN" />
        <p className={p.description}>Matches exact HETATM residue names across the retained chains. Other hetero groups and metal ions are kept unless explicitly selected.</p>
      </div>
      {!valid && <Alert message="Enter up to 20 residue codes of 1–3 letters or digits." />}
      {error && <Alert message={error} onDismiss={() => setError('')} />}
      <div className={`${s.actions} ${p.actions}`}>
        <button type="button" className={s.btnSecondary} disabled={disabled || !valid || !(water || hydrogen || chain || parsed.length)}
          onClick={() => void run(false)}>Preview Edit</button>
      </div>
      {pending && <p role="status" className={p.description}>{pending}</p>}
      {preview && <div className={p.details}>
        <h3 ref={resultHeading} tabIndex={-1}>{saved ? 'Edited PDB Saved' : 'Edit Preview'}</h3>
        <p>{preview.integrity.atom_delta} atom records removed · {preview.integrity.residue_delta} protein residues removed</p>
        <p className={p.description}>{preview.removed_waters} water atoms · {preview.removed_targeted_hetero} targeted HETATM records · {preview.removed_hydrogens} explicit H/D atoms</p>
        {!preview.integrity.atom_delta && <p className={p.description}>Nothing matched the selected options. No copy will be saved.</p>}
        {!!preview.warnings.length && <Alert variant="warning" message={preview.warnings.join(' ')} />}
        {saved ? <Link className={s.btnSecondary} to={`/prepare?${new URLSearchParams({ project: projectId, receptor: structureVersion(saved) })}`}>Prepare Edited Copy</Link>
          : <button type="button" className={s.btnPrimary} disabled={disabled || !preview.integrity.atom_delta}
            onClick={() => void run(true)}>Save Edited PDB</button>}
      </div>}
    </div>
  </details>
}
