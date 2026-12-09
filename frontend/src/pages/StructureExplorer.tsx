/* ================================================================
   Structure Explorer — provenance-aware multi-source 3D workbench
   ================================================================ */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import * as api from '@/lib/api'
import type { StructureAsset, StructureSource } from '@/types/api'
import { useKernel } from '@/hooks/useKernel'
import { useToast } from '@/context/ToastContext'
import { useWorkspace } from '@/hooks/useWorkspace'
import {
  Alert,
  CopyButton,
  FilePicker,
  PageShell,
  PathDisplay,
  StructureViewer,
} from '@/components/shared'
import s from '@/styles/shared.module.css'
import styles from './StructureExplorer.module.css'
import ProjectLigandPreparation from './ProjectLigandPreparation'
import ViewerActivity from '@/components/shared/ViewerActivity'
import type { ViewerActivityEntry, ViewerNotice } from '@/components/shared/ViewerActivity'


interface SourceDefinition {
  id: StructureSource
  label: string
  shortLabel: string
  eyebrow: string
  placeholder: string
  hint: string
  classification: string
}

const SOURCES: SourceDefinition[] = [
  {
    id: 'pdb',
    label: 'RCSB Protein Data Bank',
    shortLabel: 'PDB',
    eyebrow: 'Experimental',
    placeholder: 'e.g. 1HVR or pdb_00001HVR',
    hint: 'Loads the current PDBx/mmCIF coordinates from RCSB.',
    classification: 'experimental',
  },
  {
    id: 'pdb_ihm',
    label: 'PDB Integrative / Hybrid Methods',
    shortLabel: 'PDB-IHM',
    eyebrow: 'Integrative',
    placeholder: 'Enter a released PDB-IHM accession',
    hint: 'Metadata is checked for an integrative or hybrid method label.',
    classification: 'integrative/hybrid',
  },
  {
    id: 'swiss_model',
    label: 'SWISS-MODEL Repository',
    shortLabel: 'SWISS-MODEL',
    eyebrow: 'Homology',
    placeholder: 'e.g. P07900',
    hint: 'Enter a UniProt accession; the highest-ranked current homology model is selected.',
    classification: 'homology model',
  },
  {
    id: 'alphafold',
    label: 'AlphaFold Protein Structure Database',
    shortLabel: 'AlphaFold DB',
    eyebrow: 'Predicted',
    placeholder: 'e.g. P00533',
    hint: 'Loads the latest available model and records its mean pLDDT and version.',
    classification: 'predicted',
  },
  {
    id: 'model_archive',
    label: 'ModelArchive via 3D-Beacons',
    shortLabel: 'ModelArchive',
    eyebrow: 'Computational',
    placeholder: 'UniProt accession or direct HTTPS coordinate URL',
    hint: 'Discovers provider-matched models through 3D-Beacons, or accepts a direct ModelArchive coordinate URL.',
    classification: 'computational model',
  },
  {
    id: 'pubchem',
    label: 'PubChem 3D Conformer',
    shortLabel: 'PubChem',
    eyebrow: 'Ligand only',
    placeholder: 'e.g. 2244 or aspirin',
    hint: 'Loads a 3D SDF conformer. PubChem entries are small molecules, not proteins.',
    classification: 'small molecule',
  },
  {
    id: 'url',
    label: 'Validated remote structure',
    shortLabel: 'URL',
    eyebrow: 'Remote file',
    placeholder: 'https://…/structure.cif',
    hint: 'HTTPS only. Private-network addresses and files larger than 50 MB are rejected.',
    classification: 'unclassified',
  },
  {
    id: 'local_file',
    label: 'Local molecular structure',
    shortLabel: 'Local file',
    eyebrow: 'On this computer',
    placeholder: 'Choose or drop a structure file',
    hint: 'PDB, PDBQT, mmCIF/CIF, MOL2, SDF, and MOL are supported.',
    classification: 'local/unclassified',
  },
]

const STRUCTURE_FILTERS = [
  { name: 'Molecular structures', extensions: ['pdb', 'pdbqt', 'cif', 'mmcif', 'mcif', 'mol2', 'sdf', 'mol'] },
]

function readableBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

function readableValue(value: unknown): string {
  if (Array.isArray(value)) return value.map(readableValue).join(', ')
  if (value && typeof value === 'object') return JSON.stringify(value)
  return String(value)
}

export default function StructureExplorer() {
  const [searchParams] = useSearchParams()
  const project = searchParams.get('project')
  const preparation = searchParams.get('prepareLigand')
  const { addLog } = useKernel()
  const { addToast } = useToast()
  const { paths, ready } = useWorkspace()
  const [source, setSource] = useState<StructureSource>('pdb')
  const [identifier, setIdentifier] = useState('')
  const [localPath, setLocalPath] = useState('')
  const [overlayPath, setOverlayPath] = useState('')
  const [outputDir, setOutputDir] = useState('')
  const [asset, setAsset] = useState<StructureAsset | null>(null)
  const [retry,setRetry]=useState(0)
  const canvasFailed=useRef(false)
  const viewerKey = `${asset?.path ?? 'empty'}|${asset?.sha256 ?? ''}|${overlayPath}|${retry}`
  const [showingDensity, setShowingDensity] = useState(false)
  const [densityOwner, setDensityOwner] = useState(viewerKey)
  if (densityOwner !== viewerKey) {
    setDensityOwner(viewerKey)
    setShowingDensity(false)
  }
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [activity,setActivity]=useState<ViewerActivityEntry[]>([])
  const activityId=useRef(0)
  const record=useCallback((notice:ViewerNotice)=>{
    const entry={...notice,id:++activityId.current,time:new Date().toISOString()}
    setActivity(rows=>[entry,...rows.slice(0,24)])
  },[])
  const recordSource=useCallback((asset:StructureAsset)=>{
    record({level:'success',area:'Source',message:`${asset.display_name} checked and fingerprinted.`})
    for(const message of new Set(asset.warnings)) record({level:'warning',area:'Source',message})
  },[record])
  const queryLoaded = useRef(false)
  const abortRef = useRef<AbortController | null>(null)

  const selectedSource = useMemo(
    () => SOURCES.find(item => item.id === source) ?? SOURCES[0],
    [source],
  )

  useEffect(() => {
    if (ready && !outputDir) setOutputDir(paths.structures)
  }, [ready, outputDir, paths.structures])

  const inspectLocal = useCallback(async (path: string) => {
    if (!path) return
    abortRef.current?.abort()
    const controller = new AbortController()
    abortRef.current = controller
    setLoading(true)
    setError('')
    addLog(`Inspecting local structure: ${path}`)
    record({level:'info',area:'Source',message:'Checking a local structure file…'})
    try {
      const response = await api.inspectStructure(path, controller.signal)
      if (controller.signal.aborted) return
      if (canvasFailed.current) setRetry(value=>value+1)
      setAsset(response.asset)
      recordSource(response.asset)
      addLog(`✓ Structure ready: ${response.asset.display_name} (${response.asset.format})`)
    } catch (err) {
      if (controller.signal.aborted) return
      const message = err instanceof Error ? err.message : 'Could not inspect structure'
      setError(message)
      record({level:'error',area:'Source',message})
      addLog(`✗ Structure viewer: ${message}`)
      addToast(message, 'error')
    } finally {
      if (!controller.signal.aborted) setLoading(false)
    }
  }, [addLog, addToast, record, recordSource])

  useEffect(() => {
    const path = searchParams.get('path')
    if (!path || queryLoaded.current) return
    queryLoaded.current = true
    const overlay = searchParams.get('overlay')
    setSource('local_file')
    setLocalPath(path)
    if (overlay) setOverlayPath(overlay)
    void inspectLocal(path)
  }, [searchParams, inspectLocal])

  useEffect(() => () => abortRef.current?.abort(), [])

  const chooseSource = (next: StructureSource) => {
    abortRef.current?.abort()
    setSource(next)
    setIdentifier('')
    setLocalPath('')
    setAsset(null)
    setError('')
    setLoading(false)
  }

  const handleLoad = async () => {
    if (source === 'local_file') {
      await inspectLocal(localPath)
      return
    }
    if (!identifier.trim() || !outputDir) return

    abortRef.current?.abort()
    const controller = new AbortController()
    abortRef.current = controller
    setLoading(true)
    setError('')
    setAsset(null)
    addLog(`Loading ${selectedSource.shortLabel}: ${identifier.trim()}…`)
    record({level:'info',area:'Source',message:`Requesting a structure from ${selectedSource.shortLabel}…`})
    try {
      const response = await api.loadStructure({
        source,
        identifier: identifier.trim(),
        output_dir: outputDir,
      }, controller.signal)
      if (controller.signal.aborted) return
      setAsset(response.asset)
      recordSource(response.asset)
      addLog(`✓ ${response.asset.display_name} cached and fingerprinted`)
    } catch (err) {
      if (controller.signal.aborted) return
      const message = err instanceof Error ? err.message : 'Could not load structure'
      setError(message)
      record({level:'error',area:'Source',message})
      addLog(`✗ Structure source: ${message}`)
      addToast(message, 'error')
    } finally {
      if (!controller.signal.aborted) setLoading(false)
    }
  }

  const canLoad = source === 'local_file'
    ? Boolean(localPath)
    : Boolean(identifier.trim() && outputDir)
  const onViewerActivity=useCallback((notice:ViewerNotice)=>{
    record(notice)
    if(notice.area==='Canvas'){
      canvasFailed.current=notice.level==='error'
      if(notice.level==='success') addToast(notice.message,'success')
    }
  },[record,addToast])

  return (
    <PageShell
      emoji="🧊"
      title="3D Structure Viewer"
      subtitle="Load proteins and ligands from public structure resources or local files, with traceable provenance."
      infoTooltip="Interactive Mol* workbench for experimental, integrative, predicted, and small-molecule structures. Source classification and checksums travel with every loaded asset."
    >
      {project && preparation && <ProjectLigandPreparation key={`${project}/${preparation}`} projectId={project} assetId={preparation} />}
      <div className={styles.sourceStrip} role="tablist" aria-label="Structure source">
        {SOURCES.map(item => (
          <button
            key={item.id}
            type="button"
            role="tab"
            aria-selected={source === item.id}
            className={`${styles.sourceTab} ${source === item.id ? styles.sourceTabActive : ''}`}
            onClick={() => chooseSource(item.id)}
          >
            <span className={styles.sourceEyebrow}>{item.eyebrow}</span>
            <span>{item.shortLabel}</span>
          </button>
        ))}
      </div>

      <div className={styles.workbench}>
        <aside className={styles.controlRail}>
          <div className={styles.railHeader}>
            <span className={styles.railIndex}>SOURCE 01</span>
            <h2>{selectedSource.label}</h2>
            <p>{selectedSource.hint}</p>
          </div>

          {source === 'local_file' ? (
            <FilePicker
              label="Structure file"
              value={localPath}
              onChange={setLocalPath}
              placeholder={selectedSource.placeholder}
              filters={STRUCTURE_FILTERS}
              recentKey="structure-viewer-main"
            />
          ) : (
            <div className={s.formGroup}>
              <label className={s.label} htmlFor="structure-identifier">Identifier or address</label>
              <input
                id="structure-identifier"
                className={s.inputMono}
                value={identifier}
                placeholder={selectedSource.placeholder}
                onChange={event => setIdentifier(event.target.value)}
                onKeyDown={event => {
                  if (event.key === 'Enter' && canLoad && !loading) void handleLoad()
                }}
                spellCheck={false}
              />
            </div>
          )}

          {source !== 'local_file' && (
            <FilePicker
              label="Validated cache folder"
              value={outputDir}
              onChange={setOutputDir}
              placeholder="Select structure cache folder…"
              directory
              recentKey="structure-viewer-cache"
            />
          )}

          <button
            type="button"
            className={`${s.btnPrimary} ${styles.loadButton}`}
            onClick={() => void handleLoad()}
            disabled={!canLoad || loading}
          >
            {loading ? <><span className={s.spinnerSmall} /> Resolving structure…</> : 'Load into 3D workbench'}
          </button>

          <div className={styles.classificationCard}>
            <span>Expected class</span>
            <strong>{selectedSource.classification}</strong>
            <p>The downloaded metadata remains authoritative and may add a warning.</p>
          </div>

          <div className={styles.overlaySection}>
            <div>
              <span className={styles.railIndex}>OPTIONAL LAYER</span>
              <h3>Overlay ligand or pose</h3>
            </div>
            <FilePicker
              value={overlayPath}
              onChange={setOverlayPath}
              placeholder="Choose ligand/pose file…"
              filters={STRUCTURE_FILTERS}
              recentKey="structure-viewer-overlay"
            />
            {overlayPath && (
              <button type="button" className={styles.clearLink} onClick={() => setOverlayPath('')}>
                Remove overlay
              </button>
            )}
          </div>
        </aside>

        <main className={styles.viewerStage}>
          <div className={styles.stageHeader}>
            <div>
              <span className={styles.railIndex}>MOLECULAR CANVAS</span>
              <h2>{asset?.display_name ?? (showingDensity ? 'Density map' : 'Awaiting a structure')}</h2>
            </div>
            {asset && <span className={styles.classBadge}>{asset.classification}</span>}
          </div>

          {error && <Alert variant="error" message={error} onDismiss={() => setError('')} />}

          <StructureViewer
            key={viewerKey}
            filePath={asset?.path}
            format={asset?.format}
            overlayFilePath={overlayPath || undefined}
            height={520}
            withScenes
            coordinateContext={{ kind: 'structure-explorer', source: asset ? {
              label: asset.display_name, format: asset.format, sha256: asset.sha256,
            } : undefined }}
            onDensityPresence={setShowingDensity}
            onActivity={onViewerActivity}
            label={asset ? `${asset.source} · ${asset.format}` : undefined}
          />

          {!asset && !loading && !showingDensity && (
            <div className={styles.canvasPrompt}>
              <span className={styles.orbitGlyph}>Cα</span>
              <div>
                <strong>Choose a source, then load a structure.</strong>
                <p>The original coordinates are preserved locally and fingerprinted before display.</p>
              </div>
            </div>
          )}
        </main>

        <aside className={styles.provenanceRail}>
          <div className={styles.railHeader}>
            <span className={styles.railIndex}>PROVENANCE 02</span>
            <h2>Structure record</h2>
          </div>
          <ViewerActivity className={styles.activity} entries={activity} onClear={()=>setActivity([])} pending={loading} />

          {!asset ? (
            <p className={styles.emptyRecord}>Source, checksum, format, model class, and retrieval time will appear here.</p>
          ) : (
            <>
              <dl className={styles.factList}>
                <div><dt>Source</dt><dd>{asset.source.replaceAll('_', ' ')}</dd></div>
                <div><dt>Identifier</dt><dd>{asset.identifier}</dd></div>
                <div><dt>Format</dt><dd>{asset.format}</dd></div>
                <div><dt>Size</dt><dd>{readableBytes(asset.bytes)}</dd></div>
                <div><dt>Retrieved</dt><dd>{new Date(asset.retrieved_at).toLocaleString()}</dd></div>
              </dl>

              <div className={styles.hashBlock}>
                <span>SHA-256</span>
                <code>{asset.sha256}</code>
                <CopyButton text={asset.sha256} />
              </div>

              {Object.keys(asset.metadata).length > 0 && (
                <div className={styles.metadataBlock}>
                  <h3>Source metadata</h3>
                  <dl className={styles.metadataList}>
                    {Object.entries(asset.metadata).map(([key, value]) => (
                      <div key={key}>
                        <dt>{key.replaceAll('_', ' ')}</dt>
                        <dd>{readableValue(value)}</dd>
                      </div>
                    ))}
                  </dl>
                </div>
              )}

              {asset.warnings.map(warning => (
                <Alert key={warning} variant="warning" message={warning} />
              ))}

              <PathDisplay label="Local structure" path={asset.path} />
              {asset.model_page_url && (
                <a
                  className={styles.sourceLink}
                  href={asset.model_page_url}
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  Open source record ↗
                </a>
              )}
            </>
          )}
        </aside>
      </div>
    </PageShell>
  )
}
