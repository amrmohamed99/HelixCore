/* ================================================================
   Prepare Receptor — PDB cleaning & PDBQT conversion wizard
   ================================================================ */

import { useState, useEffect, useRef } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import * as api from '@/lib/api'
import * as projects from '@/lib/portableProjects'
import type { PDBAnalysis, PrepareReceptorResponse } from '@/types/api'
import { useKernel } from '@/hooks/useKernel'
import { useToast } from '@/context/ToastContext'
import { useKeyboardShortcuts } from '@/hooks/useKeyboardShortcuts'
import { PageShell, FilePicker, Alert, PathDisplay, Tooltip, EmptyState, ProteinIntegrityReport } from '@/components/shared'
import ProjectReceptorEdit from './ProjectReceptorEdit'
import ProjectReceptorPreprocess from './ProjectReceptorPreprocess'
import s from '@/styles/shared.module.css'
import p from './ProjectRun.module.css'

type WizardStep = 'input' | 'configure' | 'done'

export default function PrepareReceptor() {
  const [params] = useSearchParams()
  const projectId = params.get('project') ?? ''
  const receptor = params.get('receptor') ?? ''
  return <ReceptorWizard key={`${projectId}/${receptor}`} projectId={projectId} receptor={receptor} />
}

function ReceptorWizard({ projectId, receptor }: { projectId: string; receptor: string }) {
  const { addLog } = useKernel()
  const { addToast } = useToast()
  const projectMode = !!(projectId && receptor)
  const statusHeading = useRef<HTMLHeadingElement>(null)

  /* ---- state ---- */
  const [step, setStep] = useState<WizardStep>('input')
  const [pdbPath, setPdbPath] = useState('')
  const [pdbId, setPdbId] = useState('')
  const [analyzing, setAnalyzing] = useState(false)
  const [analysis, setAnalysis] = useState<PDBAnalysis | projects.ProjectReceptorAnalysis | null>(null)
  const [preparing, setPreparing] = useState(false)
  const [editing, setEditing] = useState(false)
  const [preprocessing, setPreprocessing] = useState(false)
  const [result, setResult] = useState<PrepareReceptorResponse | projects.ProjectReceptorCleanResult | null>(null)
  const [saved, setSaved] = useState<projects.LibraryReceptorPreparation | null>(null)
  const [error, setError] = useState('')

  /* ---- cleaning options ---- */
  const [removeWater, setRemoveWater] = useState(true)
  const [removeLigands, setRemoveLigands] = useState(true)
  const [removeIons, setRemoveIons] = useState(true)
  const [addHydrogens, setAddHydrogens] = useState(true)
  const [keepChain, setKeepChain] = useState('')
  const [flexibleResidues, setFlexibleResidues] = useState<string[]>([])
  const [candidate, setCandidate] = useState('')
  const [bondPreview, setBondPreview] = useState<{ scope: string; groups?: projects.FlexibleBondGroup[]; error?: string } | null>(null)
  const [bondLocks, setBondLocks] = useState<projects.ReceptorBondLock[]>([])
  const bondRequest = useRef<AbortController | null>(null)
  const candidates = analysis && !('pdb_path' in analysis) ? analysis.flexible_residue_candidates ?? [] : []
  const allowed = candidates.filter(row => !keepChain || row.chain === keepChain)
  const selectedResidues = flexibleResidues.filter(id => allowed.some(row => row.id === id))
  const available = allowed.filter(row => !selectedResidues.includes(row.id))
  const cleaningOptions = {
    keep_chain: keepChain || undefined, remove_water: removeWater, remove_ligands: removeLigands, remove_ions: removeIons,
  }
  const bondScope = JSON.stringify([cleaningOptions, selectedResidues])
  const currentBonds = bondPreview?.scope === bondScope ? bondPreview : null
  const loadingBonds = !!currentBonds && !currentBonds.groups && !currentBonds.error
  const staleLocks = bondLocks.some(lock => !currentBonds?.groups?.some(group =>
    group.residue === lock.residue && group.bonds.some(([a, b]) => lock.atoms[0] === a && lock.atoms[1] === b)))
  const unusableLocks = currentBonds?.groups?.find(group => group.bonds.every(([a, b]) =>
    bondLocks.some(lock => lock.residue === group.residue && lock.atoms[0] === a && lock.atoms[1] === b)))
  const isBusy = preparing || editing || preprocessing

  useEffect(() => () => bondRequest.current?.abort(), [])

  useEffect(() => {
    if (projectMode) statusHeading.current?.focus()
  }, [projectMode, step])

  /* ---- handlers ---- */
  const inspectBonds = async () => {
    if (!selectedResidues.length || isBusy) return
    bondRequest.current?.abort()
    const controller = new AbortController()
    bondRequest.current = controller
    setBondPreview({ scope: bondScope })
    try {
      const { residues } = await projects.previewLibraryReceptorBonds(projectId, receptor, {
        ...cleaningOptions, flexible_residues: selectedResidues,
      }, controller.signal)
      if (controller.signal.aborted) return
      setBondPreview({ scope: bondScope, groups: residues })
    } catch (err: unknown) {
      if (!controller.signal.aborted) setBondPreview({ scope: bondScope,
        error: err instanceof Error ? err.message : 'Could not inspect rotatable bonds.' })
    }
  }

  const handleAnalyze = async () => {
    if (analyzing || (!projectMode && !pdbPath && !pdbId)) return
    setAnalyzing(true)
    setError('')
    setAnalysis(null)
    setResult(null)
    addLog(`Analyzing PDB: ${projectMode ? `project receptor ${receptor.slice(0, 8)}` : pdbId || pdbPath}…`)

    try {
      const res = projectMode ? await projects.analyzeLibraryReceptor(projectId, receptor) : await api.analyzePDB(pdbPath, pdbId || undefined)
      setAnalysis(res)
      if ('pdb_path' in res) setPdbPath(res.pdb_path)
      setKeepChain('')
      setStep('configure')
      addLog(`✓ PDB analyzed — ${res.chains.length} chains, ${res.ligands.length} ligands, ${res.water_count} waters, ${res.ions.length} ion types`)
      addToast('PDB analyzed successfully', 'success')
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Analysis failed'
      setError(msg)
      addLog(`✗ PDB analysis error: ${msg}`)
      addToast(msg, 'error')
    } finally {
      setAnalyzing(false)
    }
  }

  const handlePrepare = async () => {
    if (!analysis || isBusy || loadingBonds || staleLocks || unusableLocks) return
    setPreparing(true)
    setError('')
    const source = 'pdb_path' in analysis ? analysis.pdb_path : analysis.label
    addLog(`Preparing receptor: ${source}…`)

    try {
      const options = cleaningOptions
      let prepared: PrepareReceptorResponse | projects.ProjectReceptorCleanResult
      if ('pdb_path' in analysis) {
        prepared = await api.prepareReceptor({ ...options, pdb_path: analysis.pdb_path, add_hydrogens: addHydrogens })
      } else {
        const response = await projects.prepareLibraryReceptor(projectId, receptor, {
          ...options, ...(selectedResidues.length ? { flexible_residues: selectedResidues } : {}),
          ...(bondLocks.length ? { bond_locks: bondLocks } : {}),
        })
        prepared = response.result
        setSaved(response.preparation)
      }
      setResult(prepared)
      setStep('done')
      addLog(`✓ Receptor prepared: ${prepared.message}`)
      addToast('Receptor preparation complete', 'success')
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Preparation failed'
      setError(msg)
      addLog(`✗ Preparation error: ${msg}`)
      addToast(msg, 'error')
    } finally {
      setPreparing(false)
    }
  }

  const handleReset = () => {
    setStep('input')
    setAnalysis(null)
    setResult(null)
    setSaved(null)
    setError('')
    setPdbId('')
    setKeepChain('')
    setFlexibleResidues([])
    bondRequest.current?.abort()
    setBondPreview(null)
    setBondLocks([])
    setCandidate('')
  }

  useKeyboardShortcuts([
    { key: 'Enter', ctrl: true, action: step === 'input' ? handleAnalyze : handlePrepare, enabled: step !== 'done' },
  ])

  /* ---- wizard step indicator ---- */
  const stepLabels = [
    { key: 'input', label: '1. Select PDB', emoji: '📂' },
    { key: 'configure', label: '2. Configure', emoji: '⚙️' },
    { key: 'done', label: '3. Result', emoji: '✅' },
  ]
  const stepIndex = stepLabels.findIndex(sl => sl.key === step)

  return (
    <PageShell
      emoji="🧹"
      title="Prepare Receptor"
      subtitle="Clean PDB structures and convert to PDBQT for docking"
      infoTooltip="Remove waters, ligands, and ions from PDB files, select a chain, add hydrogens, and convert to PDBQT format for AutoDock Vina."
      helpUrl="https://openbabel.org/docs/FileFormats/Overview.html"
      nextStep={{ label: 'Pocket Analysis', path: '/pocket' }}
    >
      {/* Wizard stepper */}
      <div className={s.card} style={{ padding: '12px 16px' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          {stepLabels.map((sl, i) => (
            <div
              key={sl.key}
              style={{
                display: 'flex',
                alignItems: 'center',
                gap: 6,
                opacity: i <= stepIndex ? 1 : 0.4,
                fontWeight: i === stepIndex ? 600 : 400,
                fontSize: '0.85rem',
                transition: 'all 0.2s',
              }}
            >
              <span
                style={{
                  width: 28,
                  height: 28,
                  borderRadius: '50%',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  background: i <= stepIndex ? 'var(--accent)' : 'var(--bg-secondary)',
                  color: i <= stepIndex ? '#fff' : 'var(--text-secondary)',
                  fontSize: '0.75rem',
                  fontWeight: 700,
                  flexShrink: 0,
                }}
              >
                {i < stepIndex ? '✓' : sl.emoji}
              </span>
              <span style={{ color: i === stepIndex ? 'var(--text-primary)' : 'var(--text-secondary)' }}>
                {sl.label}
              </span>
              {i < stepLabels.length - 1 && (
                <div style={{
                  width: 32,
                  height: 2,
                  background: i < stepIndex ? 'var(--accent)' : 'var(--bg-secondary)',
                  borderRadius: 1,
                  transition: 'background 0.3s',
                }} />
              )}
            </div>
          ))}
        </div>
      </div>

      {error && <Alert variant="error" message={error} onDismiss={() => setError('')} />}

      {/* Step 1: Input */}
      {step === 'input' && (
        <section className={s.card} aria-labelledby="receptor-source-heading">
          <div className={s.cardHeader}>
            <h2 id="receptor-source-heading" className={s.cardTitle} ref={statusHeading} tabIndex={-1}>{projectMode ? 'Project Receptor Source' : 'Select PDB Source'}</h2>
          </div>

          {projectMode ? <p>Analyze receptor {receptor.slice(0, 8)} from Project Manager. Preparation saves new files in the project and leaves the source PDB unchanged.</p> : <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
            <div>
              <label className={s.label} htmlFor="prep-pdb">PDB ID (fetch from RCSB)</label>
              <div style={{ display: 'flex', gap: 8 }}>
                <input
                  id="prep-pdb"
                  className={s.input}
                  style={{ maxWidth: 160, textTransform: 'uppercase', fontFamily: 'var(--font-mono)' }}
                  value={pdbId}
                  onChange={e => setPdbId(e.target.value.toUpperCase())}
                  placeholder="e.g. 3PTB"
                  maxLength={8}
                />
                <span className={s.label} style={{ alignSelf: 'center', opacity: 0.5 }}>— or —</span>
              </div>
            </div>

            <FilePicker
              label="Local PDB File"
              value={pdbPath}
              onChange={setPdbPath}
              filters={[
                { name: 'PDB Files', extensions: ['pdb'] },
                { name: 'All Files', extensions: ['*'] },
              ]}
              placeholder="Select a .pdb file…"
            />
          </div>}

          <div className={s.actions} style={{ marginTop: 16 }}>
            <button
              className={s.btnPrimary}
              onClick={handleAnalyze}
              disabled={analyzing || (!projectMode && !pdbPath && !pdbId)}
            >
              {analyzing ? <><span className={s.spinnerSmall} /> Analyzing…</> : '🔍 Analyze PDB'}
            </button>
            <span className={s.kbdHint}>
              <kbd className={s.kbd}>Ctrl</kbd>+<kbd className={s.kbd}>Enter</kbd>
            </span>
            {projectMode && <Link className={s.btnSecondary} to="/projects">Back to Project Manager</Link>}
          </div>
          {analyzing && <p role="status">Analyzing receptor…</p>}
        </section>
      )}

      {/* Step 2: Configure */}
      {step === 'configure' && analysis && (
        <>
          {/* Analysis summary */}
          <div className={s.card}>
            <div className={s.cardHeader}>
              <h2 className={s.cardTitle} ref={statusHeading} tabIndex={-1}>PDB Analysis</h2>
              <span className={s.badgeGreen}>{analysis.atom_count.toLocaleString()} atoms</span>
            </div>
            {'label' in analysis && <p>{analysis.label} · {receptor.slice(0, 8)}</p>}
            <div className={s.statsGrid}>
              <div className={s.card} style={{ textAlign: 'center' }}>
                <strong style={{ color: 'var(--accent)', fontSize: '1.4rem' }}>{analysis.chains.length}</strong>
                <p className={s.label}>
                  Chains <Tooltip text={`Chains: ${analysis.chains.join(', ') || 'none'}`}>ⓘ</Tooltip>
                </p>
              </div>
              <div className={s.card} style={{ textAlign: 'center' }}>
                <strong style={{ color: 'var(--amber)', fontSize: '1.4rem' }}>{analysis.ligands.length}</strong>
                <p className={s.label}>
                  Ligands <Tooltip text={`Ligands: ${analysis.ligands.join(', ') || 'none'}`}>ⓘ</Tooltip>
                </p>
              </div>
              <div className={s.card} style={{ textAlign: 'center' }}>
                <strong style={{ color: 'var(--blue)', fontSize: '1.4rem' }}>{analysis.water_count}</strong>
                <p className={s.label}>Waters</p>
              </div>
              <div className={s.card} style={{ textAlign: 'center' }}>
                <strong style={{ color: 'var(--red)', fontSize: '1.4rem' }}>{analysis.ions.length}</strong>
                <p className={s.label}>
                  Ion Types <Tooltip text={`Ions: ${analysis.ions.join(', ') || 'none'}`}>ⓘ</Tooltip>
                </p>
              </div>
            </div>
          </div>

          {analysis.integrity && <ProteinIntegrityReport report={analysis.integrity} />}

          {/* Cleaning options */}
          <div className={s.card}>
            <div className={s.cardHeader}>
              <span className={s.cardTitle}>Cleaning Options</span>
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(200px, 1fr))', gap: 12 }}>
              <label className={s.label} style={{ display: 'flex', alignItems: 'center', gap: 8, cursor: 'pointer' }}>
                <input type="checkbox" checked={removeWater} onChange={e => setRemoveWater(e.target.checked)} />
                Remove waters ({analysis.water_count})
              </label>
              <label className={s.label} style={{ display: 'flex', alignItems: 'center', gap: 8, cursor: 'pointer' }}>
                <input type="checkbox" checked={removeLigands} onChange={e => setRemoveLigands(e.target.checked)} />
                Remove ligands ({analysis.ligands.length})
              </label>
              <label className={s.label} style={{ display: 'flex', alignItems: 'center', gap: 8, cursor: 'pointer' }}>
                <input type="checkbox" checked={removeIons} onChange={e => setRemoveIons(e.target.checked)} />
                Remove ions ({analysis.ions.length})
              </label>
              {!projectMode && <label className={s.label} style={{ display: 'flex', alignItems: 'center', gap: 8, cursor: 'pointer' }}>
                <input type="checkbox" checked={addHydrogens} onChange={e => setAddHydrogens(e.target.checked)} />
                Add hydrogens <Tooltip text="Add polar hydrogens and compute Gasteiger partial charges">ⓘ</Tooltip>
              </label>}
            </div>
            {projectMode && <p>Meeko assigns hydrogens and charges as part of receptor preparation.</p>}

            {/* Chain selector */}
            {analysis.chains.length > 1 && (
              <div style={{ marginTop: 16 }}>
                <label className={s.label} htmlFor="prep-chain">Keep Chain (leave empty for all)</label>
                <select
                  id="prep-chain"
                  className={s.select}
                  value={keepChain}
                  onChange={e => {
                    const chain = e.target.value
                    setKeepChain(chain)
                    setCandidate('')
                    setFlexibleResidues(old => old.filter(id => !chain || id.startsWith(`${chain}:`)))
                  }}
                  style={{ maxWidth: 160 }}
                >
                  <option value="">All chains</option>
                  {analysis.chains.map(c => (
                    <option key={c} value={c}>Chain {c}</option>
                  ))}
                </select>
              </div>
            )}

            {projectMode && <details className={p.section}>
              <summary className={p.summary}>Advanced · Flexible side chains</summary>
              <p className={p.muted}>Select up to eight residues. Leave empty for a rigid receptor. Flexible sets use the default Vina profile.</p>
              <div className={p.actions}>
                <label className={p.axis}>
                  <span className={s.label}>Side-chain residue</span>
                  <select className={s.select} value={candidate} disabled={!available.length || preparing || editing || preprocessing}
                    onChange={event => setCandidate(event.target.value)}>
                    <option value="">Select a residue</option>
                    {available.map(row => <option key={row.id} value={row.id}>{row.name} · {row.id}</option>)}
                  </select>
                </label>
                <button className={s.btnSecondary} type="button" disabled={!available.some(row => row.id === candidate) || selectedResidues.length >= 8 || isBusy}
                  onClick={() => { setFlexibleResidues(old => [...old, candidate]); setCandidate('') }}>Add side chain</button>
              </div>
              <p role="status" className={p.muted}>{selectedResidues.length ? `${selectedResidues.length} selected` : 'No flexible residues selected.'}</p>
              {selectedResidues.length > 0 && <div className={p.actions}>{selectedResidues.map(id =>
                <button className={s.btnSecondary} type="button" key={id} disabled={preparing || editing || preprocessing}
                  onClick={() => {
                    setFlexibleResidues(old => old.filter(row => row !== id))
                    setBondLocks(old => old.filter(lock => lock.residue !== id))
                  }}>Remove {id}</button>,
              )}</div>}
              {selectedResidues.length > 0 && <div className={p.actions}>
                <button className={s.btnSecondary} type="button" disabled={isBusy || loadingBonds}
                  onClick={() => void inspectBonds()}>{loadingBonds ? 'Checking rotatable bonds…' : 'Inspect rotatable bonds'}</button>
                {bondLocks.length > 0 && <button className={s.btnSecondary} type="button" disabled={isBusy}
                  onClick={() => setBondLocks([])}>Clear bond locks</button>}
              </div>}
              {loadingBonds && <p role="status" className={p.muted}>Checking the cleaned receptor with Meeko…</p>}
              {currentBonds?.error && <Alert message={currentBonds.error} />}
              {staleLocks && <p role="status" className={p.muted}>{currentBonds?.groups
                ? 'Some saved selections do not match this setup. Clear the bond locks, then select the bonds again.'
                : 'The setup changed. Inspect the bonds again to verify the locks, or clear them.'}</p>}
              {currentBonds?.groups && <div className={p.section}>
                <p className={p.muted}>Check a bond to keep it fixed during docking. Leave at least one bond flexible in each side chain.</p>
                <div className={p.choices}>{currentBonds.groups.map(({ residue, bonds }) => <fieldset key={residue} className={p.group} disabled={isBusy}>
                  <legend className={s.label}>{allowed.find(row => row.id === residue)?.name} {residue} · Bonds to lock</legend>
                  {bonds.map(([a, b]) => {
                    const matches = (lock: projects.ReceptorBondLock) =>
                      lock.residue === residue && lock.atoms[0] === a && lock.atoms[1] === b
                    return <label key={`${a}-${b}`} className={p.option}>
                      <input type="checkbox" checked={bondLocks.some(matches)} onChange={event => {
                        const checked = event.target.checked
                        setBondLocks(old => checked ? [...old, { residue, atoms: [a, b] }] : old.filter(lock => !matches(lock)))
                      }} />{a}–{b}
                    </label>
                  })}
                </fieldset>)}</div>
              </div>}
              {unusableLocks && <p role="status" className={p.muted}>Keep at least one bond flexible in {unusableLocks.residue}, or remove the side chain.</p>}
            </details>}
            <div className={s.actions} style={{ marginTop: 16 }}>
              <button className={s.btnSecondary} disabled={preparing || editing || preprocessing} onClick={() => setStep('input')}>
                ← Back
              </button>
              <button
                className={s.btnPrimary}
                onClick={handlePrepare}
                disabled={isBusy || loadingBonds || staleLocks || !!unusableLocks}
              >
                {preparing ? <><span className={s.spinnerSmall} /> Preparing…</> : '🧹 Prepare Receptor'}
              </button>
              <span className={s.kbdHint}>
                <kbd className={s.kbd}>Ctrl</kbd>+<kbd className={s.kbd}>Enter</kbd>
              </span>
            </div>
            {preparing && <p role="status">Preparing receptor…</p>}
            {projectMode && <ProjectReceptorEdit projectId={projectId} receptor={receptor} chains={analysis.chains}
              unavailable={preparing || preprocessing} onBusy={setEditing} />}
            {projectMode && <ProjectReceptorPreprocess projectId={projectId} receptor={receptor}
              unavailable={preparing || editing} onBusy={setPreprocessing} />}
          </div>
        </>
      )}

      {/* Step 3: Results */}
      {step === 'done' && result && (
        <div className={s.card}>
          <div className={s.cardHeader}>
            <h2 className={s.cardTitle} ref={statusHeading} tabIndex={-1}>Preparation Complete</h2>
            <span className={s.badgeGreen}>Success</span>
          </div>

          <div className={s.statsGrid}>
            <div className={s.card} style={{ textAlign: 'center' }}>
              <strong style={{ color: 'var(--blue)', fontSize: '1.4rem' }}>{result.removed_waters}</strong>
              <p className={s.label}>Waters Removed</p>
            </div>
            <div className={s.card} style={{ textAlign: 'center' }}>
              <strong style={{ color: 'var(--amber)', fontSize: '1.4rem' }}>{result.removed_ligands}</strong>
              <p className={s.label}>Ligand Atoms Removed</p>
            </div>
            <div className={s.card} style={{ textAlign: 'center' }}>
              <strong style={{ color: 'var(--red)', fontSize: '1.4rem' }}>{result.removed_ions}</strong>
              <p className={s.label}>Ions Removed</p>
            </div>
          </div>

          <div style={{ marginTop: 16, display: 'flex', flexDirection: 'column', gap: 10 }}>
            <div className={s.actions}>
              <span className={s.label}>Preparation Engine</span>
              <span className={s.mono}>{saved ? `Meeko ${saved.meeko_version}` : result.prep_engine ?? 'meeko'}</span>
            </div>
            {'clean_pdb_path' in result && <><div>
              <span className={s.label}>Clean PDB</span>
              <PathDisplay path={result.clean_pdb_path} />
            </div>
            <div>
              <span className={s.label}>Output PDBQT</span>
              <PathDisplay path={result.output_path} />
            </div></>}
            {saved && <p role="status">{saved.flexible_residues?.length
              ? `Flexible receptor saved: ${saved.flexible_residues.join(', ')}. The source is unchanged.`
              : 'Cleaned PDB and prepared PDBQT saved to the project. The source is unchanged.'}</p>}
            {!!saved?.bond_locks?.length && <p className={p.muted}>Locked bonds: {saved.bond_locks.map(lock =>
              `${lock.residue} ${lock.atoms.join('–')}`).join(', ')}</p>}
          </div>

          <div className={s.actions} style={{ marginTop: 16 }}>
            {saved ? <>
              <Link className={s.btnPrimary} to={`/docking?${new URLSearchParams({ project: projectId, receptor: projects.structureVersion(saved.prepared_path) })}`}>Use in Project Docking</Link>
              <Link className={s.btnSecondary} to="/projects">Back to Project Manager</Link>
            </> : <button className={s.btnSecondary} onClick={handleReset}>
              🔄 Prepare Another
            </button>}
          </div>

          {result.warnings?.length ? (
            <div style={{ marginTop: 12 }}>
              <Alert variant="warning" message={result.warnings.join(' ')} />
            </div>
          ) : null}
        </div>
      )}

      {step === 'done' && result?.integrity && <ProteinIntegrityReport comparison={result.integrity} />}

      {/* Empty state */}
      {!projectMode && step === 'input' && !analyzing && !error && (
        <EmptyState
          icon="🧹"
          title="No Receptor Prepared"
          description="Enter a PDB ID or select a local PDB file to clean and convert for docking."
        />
      )}
    </PageShell>
  )
}
