import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import Alert from '@/components/shared/Alert'
import StructureViewer from '@/components/shared/StructureViewer'
import * as api from '@/lib/portableProjects'
import type { LibraryLigandPreparation, PortableProject } from '@/lib/portableProjects'
import s from '@/styles/shared.module.css'
import p from './PortableProjects.module.css'

function parsePair(value: string): [number, number] | null {
  const match = value.trim().match(/^(\d{1,3})\s+([0-9]{1,3})$/)
  if (!match) return null
  const a = Number(match[1]), b = Number(match[2])
  return a !== b && a > 0 && b > 0 && a <= 512 && b <= 512 ? [a, b] : null
}

export default function ProjectLigandPreparation({ projectId, assetId }: { projectId: string; assetId: string }) {
  const [project, setProject] = useState<PortableProject | null>(null)
  const [generate, setGenerate] = useState(false)
  const [amides, setAmides] = useState(false)
  const [ringPolicy, setRingPolicy] = useState<'auto' | 'rigid' | 'explicit'>('auto')
  const [cutInput, setCutInput] = useState('')
  const [lock, setLock] = useState(false)
  const [smarts, setSmarts] = useState('')
  const [matchInput, setMatchInput] = useState('')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const [preview, setPreview] = useState<{ data?: string; error?: string } | null>(null)
  const [result, setResult] = useState<LibraryLigandPreparation | null>(null)
  const heading = useRef<HTMLHeadingElement>(null)
  const resultHeading = useRef<HTMLHeadingElement>(null)
  const path = `files/${assetId.replaceAll('-', '')}.sdf`
  const item = project?.artifacts.find(row => row.path === path && row.role === 'ligand')
  const eligible = item && project?.library_sdf_records?.some(row => row.artifact_path === path)
    && !project.archived_structure_paths?.includes(path)
  const prior = project?.ligand_preparations?.filter(row => row.source_path === path) ?? []
  const cut = ringPolicy === 'explicit' ? parsePair(cutInput) : null
  const patternPair = lock ? parsePair(matchInput) : null
  const valid = (ringPolicy !== 'explicit' || cut !== null) && (!lock || (!!smarts.trim() && patternPair !== null))

  useEffect(() => {
    heading.current?.focus()
    const abort = new AbortController()
    api.openPortable(projectId, abort.signal).then(setProject).catch(err => {
      if (!abort.signal.aborted) setError(err.message)
    })
    return () => abort.abort()
  }, [projectId])

  useEffect(() => {
    const prepared = result?.prepared_path
    if (!prepared) return
    const abort = new AbortController()
    api.previewLibraryStructure(projectId, prepared, abort.signal).then(data => {
      if (!abort.signal.aborted) setPreview({data})
    }).catch(err => { if (!abort.signal.aborted) setPreview({error: err.message}) })
    return () => abort.abort()
  }, [projectId, result?.prepared_path])

  return <section className={`${s.card} ${p.library}`} aria-labelledby="project-ligand-prep">
    <div className={p.header}>
      <h2 id="project-ligand-prep" ref={heading} tabIndex={-1} className={s.cardTitle}>Prepare Project Ligand</h2>
      <Link className={s.btnSecondary} to="/projects">Back to Project Manager</Link>
    </div>
    {!project && !error && <p className={p.description} role="status">Loading selected ligand…</p>}
    {error && <Alert message={error} onDismiss={project ? () => setError('') : undefined} />}
    {project && !eligible && <Alert message="Choose a non-archived, indexed SDF ligand in Project Manager." />}
    {eligible && <form className={p.details} onSubmit={async (event) => {
      event.preventDefault()
      if (pending || !valid) return
      setPending(true); setError(''); setResult(null); setPreview(null)
      try {
        const response = await api.prepareLibraryLigand(projectId, assetId, generate, {
          flexible_amides: amides, rigid_macrocycles: ringPolicy === 'rigid', ring_cut: cut,
          locked_torsion: patternPair ? { smarts: smarts.trim(), pair: patternPair } : null,
        })
        setProject(response.project)
        setResult(response.preparation)
        requestAnimationFrame(() => {
          resultHeading.current?.focus({ preventScroll: true })
          resultHeading.current?.scrollIntoView({ block: 'center' })
        })
      } catch (err) { setError(err instanceof Error ? err.message : 'Ligand preparation failed') }
      finally { setPending(false) }
    }}>
      <p className={p.name}>{item.label} · {assetId.slice(0, 8)}</p>
      <div className={s.formGroup}>
        <label className={s.label} htmlFor="project-ligand-coordinates">Coordinates</label>
        <select id="project-ligand-coordinates" className={s.input} value={generate ? 'generate' : 'keep'}
          disabled={pending} onChange={(event) => setGenerate(event.target.value === 'generate')}>
          <option value="keep">Keep source 3D coordinates</option>
          <option value="generate">Generate 3D conformer</option>
        </select>
      </div>
      <p className={p.description}>Meeko creates a Vina PDBQT. Existing 3D heavy-atom positions are kept unless you choose to generate a conformer. The original SDF is not changed.</p>
      <details className={p.details}>
        <summary>Advanced · Ligand flexibility</summary>
        <div className={p.details}>
          <label><input type="checkbox" checked={amides} disabled={pending} onChange={event => setAmides(event.target.checked)} /> Allow amide rotation</label>
          <div className={s.formGroup}>
            <label className={s.label} htmlFor="ligand-ring-policy">Macrocycles</label>
            <select className={s.select} id="ligand-ring-policy" value={ringPolicy} disabled={pending}
              onChange={event => setRingPolicy(event.target.value as typeof ringPolicy)}>
              <option value="auto">Let Meeko choose</option>
              <option value="rigid">Keep macrocycles rigid</option>
              <option value="explicit">Specify one ring cut</option>
            </select>
          </div>
          {ringPolicy === 'explicit' && <div className={s.formGroup}>
            <label className={s.label} htmlFor="ligand-ring-cut">Ring-cut atom numbers</label>
            <input id="ligand-ring-cut" type="text" className={s.input} maxLength={12} value={cutInput}
              disabled={pending} aria-invalid={!!cutInput && !cut} aria-describedby="ligand-ring-cut-help"
              onChange={event => setCutInput(event.target.value)} placeholder="e.g. 3 4" />
            <p id="ligand-ring-cut-help" className={p.description}>Use two distinct 1-based atom numbers from the source SDF. Choose a non-aromatic carbon–carbon single bond in a ring of 7–33 atoms.</p>
          </div>}
          <label><input type="checkbox" checked={lock} disabled={pending} onChange={event => setLock(event.target.checked)} /> Lock torsions by SMARTS pattern</label>
          {lock && <>
            <div className={s.formGroup}>
              <label className={s.label} htmlFor="ligand-torsion-pattern">SMARTS pattern</label>
              <input id="ligand-torsion-pattern" type="text" className={s.input} maxLength={128} value={smarts}
                disabled={pending} onChange={event => setSmarts(event.target.value)} />
            </div>
            <div className={s.formGroup}>
              <label className={s.label} htmlFor="ligand-torsion-match">Bond positions in pattern</label>
              <input id="ligand-torsion-match" type="text" className={s.input} maxLength={12} value={matchInput}
                disabled={pending} aria-invalid={!!matchInput && !patternPair} aria-describedby="ligand-torsion-help"
                onChange={event => setMatchInput(event.target.value)} placeholder="e.g. 2 3" />
              <p id="ligand-torsion-help" className={p.description}>Enter two 1-based positions within the pattern. Every match must select a non-ring single bond between heavy atoms.</p>
            </div>
          </>}
        </div>
      </details>
      <div className={`${s.actions} ${p.actions}`}><button type="submit" className={s.btnPrimary} disabled={pending || !valid}>Prepare Ligand</button></div>
      {pending && <p role="status" className={p.description}>Preparing ligand…</p>}
    </form>}
    {result && <div className={p.details}>
      <h3 tabIndex={-1} ref={resultHeading}>Preparation result</h3>
      <p role="status">Prepared ligand saved to the project library.</p>
      <p className={p.description}>Meeko {result.meeko_version} · RDKit {result.rdkit_version} · {
        result.coordinate_mode === 'source-3d' ? 'Source 3D coordinates retained' : 'Generated 3D conformer (ETKDGv3, seed 42)'
      } · {result.source_heavy_atoms} source heavy atoms</p>
      <FlexibilitySummary row={result} />
      <div className={`${s.actions} ${p.actions}`}>
        <Link className={s.btnSecondary}
          to={`/docking?${new URLSearchParams({ project: projectId, ligand: api.structureVersion(result.prepared_path) })}`}>Use in Project Docking</Link>
      </div>
      {preview?.error ? <Alert message={preview.error} /> : preview?.data
        ? <StructureViewer data={preview.data} format="pdbqt" label="Prepared ligand" height={320} withViewerStyles ligandPreview />
        : <p role="status" className={p.description}>Loading prepared structure preview…</p>}
    </div>}
    {!!prior.length && <details className={p.details}>
      <summary>Saved preparations ({prior.length})</summary>
      {[...prior].reverse().map(row => <div key={row.prepared_path} className={p.details}>
        <p className={p.name}>{project?.artifacts.find(artifact => artifact.path === row.prepared_path)?.label ?? 'Prepared ligand'}</p>
        <FlexibilitySummary row={row} />
        <div className={`${s.actions} ${p.actions}`}><Link className={s.btnSecondary}
          to={`/docking?${new URLSearchParams({ project: projectId, ligand: api.structureVersion(row.prepared_path) })}`}>Open in Project Docking</Link></div>
      </div>)}
    </details>}
  </section>
}

function FlexibilitySummary({ row }: { row: LibraryLigandPreparation }) {
  if (!row.flexibility || row.emitted_branches == null) return <p className={p.description}>No flexibility details were recorded for this earlier preparation.</p>
  const profile = row.flexibility
  return <p className={p.description}>
    {row.emitted_branches} PDBQT branches · {profile.flexible_amides ? 'Amide rotation allowed' : 'Standard amide handling'} · {
      profile.rigid_macrocycles ? 'Rigid macrocycles' : profile.ring_cut ? 'Explicit ring cut' : 'Automatic ring handling'
    }{row.ring_cuts?.length ? ` · Cut at source atoms ${row.ring_cuts.map(pair => pair.join('–')).join(', ')}` : ''}
    {profile.locked_torsion ? ` · Locked pattern ${profile.locked_torsion.smarts} (${profile.locked_torsion.pair.join('–')})` : ''}
  </p>
}
