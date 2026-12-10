import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { Alert, TableSkeleton } from '@/components/shared'
import { useToast } from '@/context/ToastContext'
import * as api from '@/lib/portableProjects'
import type { LibraryProvider, PortableProject, SdfImportRecord, StructureRole } from '@/lib/portableProjects'
import ProjectLibrary from './ProjectLibrary'
import s from '@/styles/shared.module.css'
import p from './PortableProjects.module.css'

type NameForm = { action: 'create' | 'copy' | 'migrate'; sourceId?: string; name: string }
type LegacySource = { id: string; name: string }
type ReceiptRow = SdfImportRecord & {
  file: string
  key: string
}
const FOLDER_PICKER = { webkitdirectory: '' }
const STRUCTURE_FORMATS = { receptor: /\.(pdb|pdbqt|cif|mol2)$/i, ligand: /\.(pdb|pdbqt|cif|mol2|sdf)$/i }
const MAX_IMPORT_BYTES = 24 * 1024 * 1024

export default function PortableProjects({ migration, onMigrationHandled }: {
  migration: LegacySource | null
  onMigrationHandled: () => void
}) {
  const [projects, setProjects] = useState<PortableProject[]>([])
  const [active, setActive] = useState<PortableProject | null>(null)
  const [form, setForm] = useState<NameForm | null>(null)
  const [role, setRole] = useState<StructureRole>('receptor')
  const [provider, setProvider] = useState<LibraryProvider>('rcsb')
  const [providerInput, setProviderInput] = useState('')
  const [sdfProperty, setSdfProperty] = useState('')
  const [importReceipt, setImportReceipt] = useState<{ project: string; rows: ReceiptRow[] } | null>(null)
  const [receiptPage, setReceiptPage] = useState(0)
  const [pending, setPending] = useState('Loading portable projects…')
  const [librarySaving, setLibrarySaving] = useState(false)
  const [listReady, setListReady] = useState(false)
  const [error, setError] = useState('')
  const [closeActivity, setCloseActivity] = useState<{ status: 'active' | 'interrupted'; run_id: string } | null>(null)
  const [reload, setReload] = useState(0)
  const nameInput = useRef<HTMLInputElement>(null)
  const newButton = useRef<HTMLButtonElement>(null)
  const title = useRef<HTMLHeadingElement>(null)
  const importInput = useRef<HTMLInputElement>(null)
  const attachInput = useRef<HTMLInputElement>(null)
  const folderInput = useRef<HTMLInputElement>(null)
  const receiptTitle = useRef<HTMLHeadingElement>(null)
  const openButton = useRef<HTMLButtonElement | null>(null)
  const keepOpen = useRef<HTMLButtonElement>(null)
  const closeButton = useRef<HTMLButtonElement>(null)
  const restoreFocus = useRef<HTMLElement | null>(null)
  const { addToast } = useToast()

  useEffect(() => {
    const abort = new AbortController()
    api.listPortable(abort.signal).then(({ projects }) => {
      setProjects(projects)
      setListReady(true)
    }).catch((err: Error) => {
      if (!abort.signal.aborted) setError(err.message)
    }).finally(() => { if (!abort.signal.aborted) setPending('') })
    return () => abort.abort()
  }, [reload])

  useEffect(() => {
    if (!migration || pending) return
    restoreFocus.current = document.activeElement instanceof HTMLElement ? document.activeElement : null
    setForm({ action: 'migrate', sourceId: migration.id, name: migration.name })
    onMigrationHandled()
  }, [migration, onMigrationHandled, pending])

  const formAction = form?.action
  useEffect(() => { if (formAction) nameInput.current?.focus() }, [formAction])
  useEffect(() => { if (closeActivity) keepOpen.current?.focus() }, [closeActivity])

  function beginForm(next: NameForm) {
    restoreFocus.current = document.activeElement instanceof HTMLElement ? document.activeElement : null
    setError('')
    setForm(next)
  }

  function put(project: PortableProject) {
    setProjects((previous) => [...previous.filter((row) => row.project_id !== project.project_id), project]
      .sort((left, right) => left.name.localeCompare(right.name)))
    setActive(project)
    setCloseActivity(null)
  }

  function closeProject() {
    setCloseActivity(null)
    setActive(null)
    const previous = openButton.current
    requestAnimationFrame(() => previous?.isConnected ? previous.focus() : newButton.current?.focus())
  }

  async function perform(message: string, action: () => Promise<void>) {
    setPending(message)
    setError('')
    try {
      await action()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Portable project operation failed')
    } finally {
      setPending('')
    }
  }

  function focusProject() {
    requestAnimationFrame(() => title.current?.focus())
  }

  const busy = pending !== '' || librarySaving
  const receipt = importReceipt && importReceipt.project === active?.project_id ? importReceipt.rows : null
  const accessions = providerInput.trim().split(/[\s,]+/).filter(Boolean)
  const invalidBatch = accessions.length > 10 || accessions.some(id => id.length > 48)

  function importSelection(input: HTMLInputElement, fromFolder = false) {
    const files = Array.from(input.files ?? [])
    input.value = ''
    if (!files.length || !active || busy) return
    if (files.length > 30) {
      setError('Choose up to 30 files at a time. For a larger folder, import smaller groups.')
      return
    }
    setImportReceipt(null)
    void perform('Importing structures…', async () => {
      const rows: ReceiptRow[] = []
      let latest: PortableProject | null = null
      for (const [index, file] of files.entries()) {
        const source = fromFolder ? file.webkitRelativePath || file.name : file.name
        try {
          if (!STRUCTURE_FORMATS[role].test(file.name)) throw new Error('Unsupported structure format for this role')
          if (file.size > MAX_IMPORT_BYTES) throw new Error('Structure file exceeds 24 MiB')
          const result = role === 'ligand' && /\.sdf$/i.test(file.name)
            ? await api.importLibrarySdf(active.project_id, file, sdfProperty.trim())
            : await api.importLibraryFile(active.project_id, file, role)
          latest = result.project
          rows.push(...result.records.map((row) => ({ ...row, file: source, key: `${index}:${row.ordinal}` })))
        } catch (err) {
          rows.push({ ordinal: 0, label: file.name, status: 'rejected', artifact_path: null,
            reason: err instanceof Error ? err.message : 'File import failed', file: source, key: `${index}:0` })
        }
      }
      if (latest) put(latest)
      setReceiptPage(0)
      setImportReceipt({ project: active.project_id, rows })
      requestAnimationFrame(() => receiptTitle.current?.focus())
    })
  }

  return (
    <section className={s.card} aria-labelledby="portable-projects-heading" aria-busy={busy}>
      <div className={`${s.cardHeader} ${p.header}`}>
        <h2 id="portable-projects-heading" className={s.cardTitle}>Portable Projects</h2>
        <div className={`${s.actions} ${p.actions}`}>
          <button className={s.btnSecondary} disabled={busy} onClick={() => importInput.current?.click()}>Import Archive</button>
          <button ref={newButton} className={s.btnPrimary} disabled={busy || !!form}
            onClick={() => beginForm({ action: 'create', name: '' })}>New Portable Project</button>
        </div>
      </div>
      <p className={p.description}>Keep selected structures with your project. Export an archive to reopen them in another Helix workspace.</p>
      <input type="file" accept=".zip" ref={importInput} hidden aria-label="Helix project archive"
        onChange={(event) => {
          const file = event.currentTarget.files?.[0]
          event.currentTarget.value = ''
          if (!file) return
          void perform('Validating archive…', async () => {
            put(await api.importPortable(file))
            setForm(null)
            addToast('Project archive imported', 'success')
            focusProject()
          })
        }} />
      {error && <Alert message={error} onDismiss={() => setError('')} />}
      <p className={pending ? p.status : p.srOnly} role="status">{pending}</p>
      {form && (
        <form className={p.details} onSubmit={(event) => {
          event.preventDefault()
          if (!form.name.trim() || busy) return
          void perform('Saving project…', async () => {
            const result = form.action === 'copy' && form.sourceId
              ? await api.copyPortable(form.sourceId, form.name.trim())
              : await api.createPortable(form.name.trim(), form.action === 'migrate' ? form.sourceId : undefined)
            put(result)
            setForm(null)
            addToast('Portable project saved', 'success')
            focusProject()
          })
        }}>
          <div className={s.formGroup}>
            <label className={s.label} htmlFor="portable-project-name">{form.action === 'copy' ? 'Copy name' : 'Portable project name'}</label>
            <input id="portable-project-name" ref={nameInput} className={s.input} value={form.name}
              maxLength={160} disabled={busy} required onChange={(event) => setForm({ ...form, name: event.target.value })} />
          </div>
          {form.action === 'migrate' && <p className={p.description}>Copies the project details only. Existing files and session settings are not transferred automatically. The original stays unchanged.</p>}
          <div className={`${s.actions} ${p.actions}`}>
            <button className={s.btnPrimary} type="submit" disabled={busy || !form.name.trim()}>
              {form.action === 'copy' ? 'Save Copy' : 'Create Project'}
            </button>
            <button className={s.btnSecondary} type="button" disabled={busy} onClick={() => {
              setForm(null)
              const previous = restoreFocus.current
              requestAnimationFrame(() => previous?.isConnected ? previous.focus() : newButton.current?.focus())
            }}>Cancel</button>
          </div>
        </form>
      )}
      {!listReady && (busy ? <TableSkeleton rows={2} cols={3} /> : (
        <button className={s.btnSecondary} onClick={() => {
          setError('')
          setPending('Loading portable projects…')
          setReload((value) => value + 1)
        }}>Retry List</button>
      ))}
      {listReady && !projects.length && <p className={p.description}>No portable projects yet. Create one or import a Helix archive.</p>}
      {projects.length > 0 && (
        <div className={s.tableScroll}>
          <table className={s.table} aria-label="Portable projects">
            <thead><tr><th>Name</th><th>Files</th><th>Action</th></tr></thead>
            <tbody>{projects.map((project) => (
              <tr key={project.project_id}>
                <td className={p.name}>{project.name}</td>
                <td>{project.artifacts.length}</td>
                <td><button className={`${s.btnSecondary} ${s.btnSmall}`} disabled={busy || !!form} aria-label={`Open ${project.name}`}
                  onClick={(event) => {
                    openButton.current = event.currentTarget
                    void perform('Opening project…', async () => {
                      put(await api.openPortable(project.project_id))
                      focusProject()
                    })
                  }}>Open</button></td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      )}
      {active && (
        <div className={p.details}>
          <div className={p.header}>
            <h3 className={p.name} ref={title} tabIndex={-1}>{active.name}</h3>
            <div className={`${s.actions} ${p.actions}`}>
              <Link className={s.btnSecondary} to={`/docking?${new URLSearchParams({ project: active.project_id,
                ...(active.runs.length && { run: active.runs[active.runs.length - 1].run_id }),
              })}`}>{active.runs.length ? 'Open Latest Run' : 'Set Up Docking'}</Link>
              <button className={s.btnSecondary} disabled={busy || !!form} onClick={() => void perform('Preparing archive…', async () => {
                const result = await api.exportPortable(active)
                if (result !== 'cancelled') addToast(result === 'saved' ? 'Project archive saved' : 'Project archive download started', 'success')
              })}>Export Archive</button>
              <button className={s.btnSecondary} disabled={busy || !!form} onClick={() => beginForm({
                action: 'copy', sourceId: active.project_id, name: `${active.name.slice(0, 153)} copy`,
              })}>Save As</button>
              <button ref={closeButton} className={s.btnSecondary} disabled={busy || !!form || !!closeActivity} onClick={() => {
                void perform('Checking project run status…', async () => {
                  const activity = await api.readRunActivity(active.project_id)
                  if (activity.status === 'idle') closeProject()
                  else setCloseActivity(activity)
                })
              }}>Close Project</button>
            </div>
          </div>
          {closeActivity && <div className={p.details} role="group" aria-label="Close project options">
            <p className={p.description}>{closeActivity.status === 'active'
              ? 'Docking is running. Closing this view keeps the run going while Helix Core stays open.'
              : 'This project has an interrupted run. Closing this view preserves its history; recover it from Docking.'}</p>
            <div className={`${s.actions} ${p.actions}`}>
              <button ref={keepOpen} className={s.btnSecondary} onClick={() => {
                setCloseActivity(null)
                requestAnimationFrame(() => closeButton.current?.focus())
              }}>Keep Project Open</button>
              <Link className={s.btnSecondary} to={`/docking?${new URLSearchParams({
                project: active.project_id, run: closeActivity.run_id,
              })}`}>Open Pair Queue</Link>
              <button className={s.btnPrimary} onClick={closeProject}>Close View Only</button>
            </div>
          </div>}
          <p className={p.description}>{active.artifacts.length} stored files · {active.runs.length} recorded runs</p>
          <details>
            <summary>Saved Viewer exports</summary>
            <section aria-label="Saved Viewer exports">
              <p className={p.description}>Only files explicitly saved to this project are included in its archive.</p>
              {!active.viewer_exports?.length ? <p>No Viewer exports saved yet.</p> :
                <ul className={p.assets}>{active.viewer_exports.map(row => {
                  const binding = row.binding
                  const details = new URLSearchParams({ project:active.project_id, run:binding.run_id, pair:binding.pair_id,
                    attempt:binding.pose.attempt_id, pose:String(binding.pose.source_ordinal) })
                  return <li key={row.export_id}>
                    <span className={p.name}>{api.viewerExportLabel[row.kind]} · pose {binding.pose.source_ordinal}</span>
                    <div className={s.actions}>
                      <Link className={s.btnSecondary} to={`/results?${details}`}>Review source pose</Link>
                      <button className={s.btnSecondary} type="button" disabled={busy || !!form}
                        onClick={() => void perform('Downloading saved export…', () => api.downloadViewerExport(active.project_id, row))}>
                        Download {api.viewerExportLabel[row.kind]}
                      </button>
                    </div>
                  </li>
                })}</ul>}
            </section>
          </details>
          <ProjectLibrary key={`library-${active.project_id}`} project={active} disabled={busy || !!form} onChange={put}
            onSaving={setLibrarySaving} />
          {active.artifacts.some((artifact) => artifact.role === 'structure_source') && <details>
            <summary>Source and preparation files kept in the archive</summary>
            <ul className={p.assets}>{active.artifacts.filter((artifact) => artifact.role === 'structure_source').map((artifact) => (
              <li key={artifact.path}><span className={p.name}>{artifact.label}</span>
                <span className={p.role}>{new Intl.NumberFormat().format(artifact.size_bytes)} bytes</span></li>
            ))}</ul>
          </details>}
          <div className={`${s.actions} ${p.actions}`}>
            <label className={s.label} htmlFor="portable-structure-role">Structure type</label>
            <select className={s.input} id="portable-structure-role" value={role} disabled={busy || !!form}
              onChange={(event) => setRole(event.target.value as StructureRole)}>
              <option value="receptor">Receptor</option>
              <option value="ligand">Ligand</option>
            </select>
            <button className={s.btnSecondary} disabled={busy || !!form} onClick={() => attachInput.current?.click()}>Add Structure</button>
            <button className={s.btnSecondary} disabled={busy || !!form} onClick={() => folderInput.current?.click()}>Add Folder</button>
          </div>
          <p className={p.description}>Import up to 30 files at a time, including subfolders. Unsupported files are listed without being transferred.</p>
          {role === 'ligand' && <details>
            <summary>SDF import options</summary>
            <label className={s.formGroup}>
              <span className={s.label}>SDF name property (optional)</span>
              <input className={s.input} maxLength={100} value={sdfProperty} disabled={busy || !!form}
                onChange={(event) => setSdfProperty(event.target.value)} />
            </label>
            <p className={p.description}>If a record has no value for this property, use its title or the filename and record number.</p>
          </details>}
          <details key={`provider-${active.project_id}`}>
            <summary>Add from a database</summary>
            <form className={p.details} aria-label="Database import" onSubmit={(event) => {
              event.preventDefault()
              if (busy || form || invalidBatch || !accessions.length) return
              setImportReceipt(null)
              void perform(`Importing from ${api.PROVIDER_NAMES[provider]}…`, async () => {
                const result = await api.importLibraryProvider(active.project_id, provider, accessions)
                put(result.project)
                setReceiptPage(0)
                setImportReceipt({ project: active.project_id, rows: result.records.map((row) => ({ ...row,
                  file: `${api.PROVIDER_NAMES[provider]} · ${accessions[row.ordinal - 1]}`, ordinal: 0, key: `provider:${row.ordinal}`,
                })) })
                requestAnimationFrame(() => receiptTitle.current?.focus())
              })
            }}>
              <div className={s.formGroup}>
                <label className={s.label} htmlFor="portable-database">Structure database</label>
                <select id="portable-database" className={s.input} value={provider} disabled={busy || !!form}
                  onChange={(event) => { setProvider(event.target.value as LibraryProvider); setProviderInput('') }}>
                  {Object.entries(api.PROVIDER_NAMES).map(([id, name]) => <option key={id} value={id}>{name}</option>)}
                </select>
              </div>
              <div className={s.formGroup}>
                <label className={s.label} htmlFor="portable-accessions">Accessions</label>
                <textarea id="portable-accessions" className={s.input} rows={2} maxLength={500} value={providerInput} disabled={busy || !!form}
                  onChange={(event) => setProviderInput(event.target.value)} placeholder={provider === 'rcsb' ? '3PTB, 1UBQ' : provider === 'pubchem' ? '2244, 2519' : 'CHEMBL25, CHEMBL113'} />
              </div>
              <p className={p.description}>Enter up to 10 IDs separated by spaces, commas or newlines. {provider === 'rcsb'
                ? 'RCSB entries are added as receptors.' : provider === 'pubchem'
                  ? 'Use numeric CIDs. PubChem supplies the 3D conformer.' : 'ChEMBL supplies a 2D record. Generate 3D later in Prepare Ligand if needed.'}</p>
              {invalidBatch && <Alert message="Choose up to 10 accessions, each at most 48 characters." />}
              <div className={s.actions}><button type="submit" className={s.btnSecondary}
                disabled={busy || !!form || invalidBatch || !accessions.length}>Import Accessions</button></div>
              {pending.startsWith('Importing from ') && <p className={p.description} aria-hidden="true">{pending}</p>}
            </form>
          </details>
          <input type="file" accept={role === 'receptor' ? '.pdb,.pdbqt,.cif,.mol2' : '.pdb,.pdbqt,.cif,.mol2,.sdf'}
            ref={attachInput} hidden multiple aria-label="Structure file" onChange={(event) => importSelection(event.currentTarget)} />
          <input type="file" {...FOLDER_PICKER} ref={folderInput} hidden multiple aria-label="Structure folder"
            onChange={(event) => importSelection(event.currentTarget, true)} />
          {receipt && <section className={p.details} aria-labelledby="portable-import-receipt">
            <h3 id="portable-import-receipt" ref={receiptTitle} tabIndex={-1}>Import Receipt</h3>
            <p className={p.description}>{receipt.filter((row) => row.status === 'imported').length} imported ·{' '}
              {receipt.filter((row) => row.status === 'duplicate').length} duplicate ·{' '}
              {receipt.filter((row) => row.status === 'rejected').length} rejected</p>
            <div className={s.tableScroll}><table className={s.table} aria-label="Structure import results">
              <thead><tr><th>Source</th><th>Name</th><th>Result</th></tr></thead>
              <tbody>{receipt.slice(receiptPage * 25, (receiptPage + 1) * 25).map((row) => <tr key={row.key}>
                <td className={p.name}>{row.file}{row.ordinal > 0 ? ` · ${row.ordinal}` : ''}</td>
                <td className={p.name}>{row.label}</td>
                <td>{row.status}{row.reason ? `: ${row.reason}` : ''}</td>
              </tr>)}</tbody>
            </table></div>
            {receipt.length > 25 && <div className={`${s.actions} ${p.actions}`} aria-label="Import receipt pages">
              <button className={s.btnSecondary} disabled={receiptPage === 0}
                onClick={() => setReceiptPage((page) => page - 1)}>Previous Results</button>
              <span className={p.role} aria-live="polite">{receiptPage * 25 + 1}–{Math.min((receiptPage + 1) * 25, receipt.length)} of {receipt.length}</span>
              <button className={s.btnSecondary} disabled={(receiptPage + 1) * 25 >= receipt.length}
                onClick={() => setReceiptPage((page) => page + 1)}>Next Results</button>
            </div>}
            <p className={p.description}>Files retain their original coordinates. Files other than prepared PDBQT still need preparation before docking.</p>
          </section>}
        </div>
      )}
    </section>
  )
}
