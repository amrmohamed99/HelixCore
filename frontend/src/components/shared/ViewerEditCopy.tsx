import { useEffect, useId, useRef, useState } from 'react'
import type { ComponentType } from 'react'
import type { Canvas3D } from 'molstar/lib/mol-canvas3d/canvas3d'
import { triggerDownload } from '@/lib/export'
import { fillViewerCopyHydrogens, previewViewerResidue } from '@/lib/api'
import s from '@/styles/shared.module.css'
import css from './StructureViewer.module.css'
import { editPdbCopy, pointDistance, moveAtDistance, writeAtomMove } from './editPdbCopy'
import type { HydrogenPolicy, Point3 } from './editPdbCopy'
import type { StructureViewerProps } from './StructureViewer'
import CopyAtomDrag from './CopyAtomDrag'

type State = 'empty' | 'loading' | 'error' | 'unsupported' | 'ready'
type Copy = ReturnType<typeof editPdbCopy>
const unavailable = {
  empty:'Load a single-model PDB structure to edit a copy.', loading:'Wait for the source to finish loading.',
  error:'Load another structure to edit a copy.', unsupported:'Editing is available for single-model PDB files. Other input formats remain viewable.',
}
const proteinResidues = 'ALA ARG ASN ASP CYS GLN GLU GLY HIS ILE LEU LYS MET PHE SER THR TRP TYR VAL'.split(' ')
const rnaResidues = ['A', 'C', 'G', 'U']
const dnaResidues = ['DA', 'DC', 'DG', 'DT']

function residueChoices(pdb: string) {
  const seen = new Set<string>()
  return pdb.split(/\r?\n/).flatMap(line => {
    if (!line.startsWith('ATOM  ') || line[16] !== ' ') return []
    const from = line.slice(17,20).trim()
    const choices = [proteinResidues, rnaResidues, dnaResidues].find(rows => rows.includes(from))
    const name = line.slice(12,16).trim()
    if (!choices || name !== (proteinResidues.includes(from) ? 'CA' : "C1'")) return []
    const key = line.slice(21,27)
    if (seen.has(key)) return []
    seen.add(key)
    return [{ serial: line.slice(6,11).trim(), key, from, choices: choices.filter(target => target !== from),
      label: `${from} · chain ${key[0].trim() || '—'} · ${key.slice(1).trim()}` }]
  })
}

type Props = {state:State;source:string;name?:string;busy:boolean;Preview:ComponentType<StructureViewerProps>}

export default function ViewerEditCopy({revision,...props}: Props & {revision:number}) {
  return <details className={css.scenes}>
    <summary>Advanced · Edit a copy</summary>
    <EditCopySession key={revision} {...props} />
  </details>
}

function EditCopySession({state,source,name,busy,Preview}: Props) {
  const id = useId()
  const [policy,setPolicy] = useState<HydrogenPolicy>('keep')
  const [copy,setCopy] = useState<Copy | null>(null)
  const [error,setError] = useState('')
  const [status,setStatus] = useState('')
  const [canvas,setCanvas] = useState<Canvas3D|null>(null)
  const [anchor,setAnchor] = useState('')
  const [movable,setMovable] = useState('')
  const [locked,setLocked] = useState(true)
  const [adjusting,setAdjusting] = useState(false)
  const [draft,setDraft] = useState<{pdb:string,serial:number,point:Point3} | null>(null)
  const [hydrogenAtom,setHydrogenAtom] = useState('')
  const [beforeFill,setBeforeFill] = useState<{copy:Copy;draft:typeof draft} | null>(null)
  const [filling,setFilling] = useState(false)
  const fillRequest = useRef<AbortController|null>(null)
  const [residue, setResidue] = useState('')
  const [replacement, setReplacement] = useState('')
  const [residuePending, setResiduePending] = useState(false)
  const [residueError, setResidueError] = useState('')
  const [residuePreview, setResiduePreview] = useState<Awaited<ReturnType<typeof previewViewerResidue>> | null>(null)
  const [priorResidue, setPriorResidue] = useState<Copy | null>(null)
  const residueRequest = useRef<AbortController | null>(null)
  const applyButton = useRef<HTMLButtonElement>(null)
  const residueSelect = useRef<HTMLSelectElement>(null)
  useEffect(()=>()=>{ fillRequest.current?.abort(); residueRequest.current?.abort() },[])
  const blocked = busy || filling || residuePending
  useEffect(() => {
    if (residuePreview && !blocked && document.activeElement === document.body) applyButton.current?.focus()
  }, [residuePreview, blocked])
  const choices = copy ? residueChoices(copy.pdb) : []
  const selectedResidue = choices.find(row => row.serial === residue)
  function clearResidue() {
    setResidue(''); setReplacement(''); setResiduePreview(null); setPriorResidue(null); setResidueError('')
  }
  const fixed = copy?.atoms.find(atom=>String(atom.serial)===anchor)
  const base = copy?.atoms.find(atom=>String(atom.serial)===movable)
  const moving = base && draft?.serial===base.serial ? {...base,point:draft.point} : base
  const targetLength = fixed&&base ? pointDistance(fixed.point,base.point) : undefined
  const distance = fixed&&moving ? pointDistance(fixed.point,moving.point) : undefined
  function commit(point:Point3) {
    if(!copy||!moving)return
    try {const next=writeAtomMove(copy.pdb,moving.serial,point);setCanvas(null);setDraft({...next,serial:moving.serial});setError('');setStatus(`Moved atom #${moving.serial} in the preview copy.`)}
    catch(reason){setError(reason instanceof Error?reason.message:'Could not move this atom.')}
  }
  function preview() {
    clearResidue()
    setCopy(null);setDraft(null);setCanvas(null);setAnchor('');setMovable('');setHydrogenAtom('');setBeforeFill(null);setAdjusting(false);setError('');setStatus('')
    try {
      setCopy(editPdbCopy(source,policy))
    } catch(reason) {setError(reason instanceof Error?reason.message:'Could not prepare the copy.')}
  }
  async function fillHydrogens() {
    if (!copy || !hydrogenAtom || blocked || fillRequest.current || residuePreview) return
    const controller=new AbortController()
    fillRequest.current=controller
    setFilling(true);setError('');setStatus('')
    try {
      const result=await fillViewerCopyHydrogens(draft?.pdb??copy.pdb,Number(hydrogenAtom),controller.signal)
      if (controller.signal.aborted) return
      if (!result.added) {setStatus(`Atom #${hydrogenAtom} did not need additional hydrogens.`);return}
      const updated=editPdbCopy(result.pdb,'keep')
      setBeforeFill({copy,draft});setPriorResidue(null);setDraft(null);setCanvas(null)
      setCopy({...copy,pdb:result.pdb,atoms:updated.atoms,outputHydrogen:updated.outputHydrogen})
      setStatus(`Added ${result.added} ${result.added===1?'hydrogen':'hydrogens'} to atom #${hydrogenAtom} in the copy.`)
    } catch(reason) {if(!controller.signal.aborted)setError(reason instanceof Error?reason.message:'Could not add hydrogens.')}
    finally {fillRequest.current=null;if(!controller.signal.aborted)setFilling(false)}
  }
  async function previewResidue() {
    if (!copy || !selectedResidue || !replacement || blocked || residueRequest.current || draft) return
    const controller = new AbortController()
    residueRequest.current = controller
    setResiduePending(true); setResidueError(''); setStatus('')
    try {
      const appPreview = await previewViewerResidue(copy.pdb, Number(residue), replacement, controller.signal)
      if (!controller.signal.aborted) { setCanvas(null); setResiduePreview(appPreview) }
    } catch (reason) {
      if (!controller.signal.aborted) setResidueError(reason instanceof Error ? reason.message : 'Could not preview the residue replacement.')
    } finally {
      residueRequest.current = null
      if (!controller.signal.aborted) setResiduePending(false)
    }
  }
  function applyResidue() {
    if (!copy || !residuePreview || blocked) return
    try {
      const next = editPdbCopy(residuePreview.pdb, 'keep')
      setPriorResidue(copy); setCopy(next); setResiduePreview(null); setBeforeFill(null)
      setCanvas(null); setAnchor(''); setMovable(''); setHydrogenAtom(''); setReplacement('')
      setStatus(`Applied ${residuePreview.source} → ${residuePreview.target} to the copy.`)
      requestAnimationFrame(()=>residueSelect.current?.focus())
    } catch (reason) { setResidueError(reason instanceof Error ? reason.message : 'Could not apply this residue preview.') }
  }
  function download() {
    if (!copy) return
    const stem = (name?.split(/[\\/]/).pop()?.replace(/\.pdb$/i,'') || 'structure').replace(/[^\w.-]/g,'_')
    triggerDownload(new Blob([draft?.pdb??copy.pdb],{type:'chemical/x-pdb'}),`${stem}-edited.pdb`)
    setStatus('Edited PDB copy exported. The original is unchanged.')
  }
  return <section className={css.sceneBody} aria-label="Edit a structure copy">
      {state !== 'ready' ? <p role="status">{unavailable[state]}</p> : <>
        <p>Make a separate PDB copy. These settings do not change the loaded structure, remove atoms on import, or prepare the copy for docking.</p>
        <div className={css.sceneFields}>
          <div className={s.formGroup}><label htmlFor={id+'-hydrogen'} className={s.label}>Hydrogen policy</label>
            <select id={id+'-hydrogen'} className={s.select} value={policy} disabled={blocked} onChange={event=>{
              clearResidue();setPolicy(event.target.value as HydrogenPolicy);setCopy(null);setDraft(null);setCanvas(null);setBeforeFill(null);setError('');setStatus('')
            }}><option value="keep">Keep existing hydrogens</option><option value="remove">Remove hydrogen atoms (H, D, T)</option></select></div>
        </div>
        <div className={css.sceneActions}>
          <button type="button" className={s.btnPrimary} disabled={blocked} onClick={preview}>Preview copy</button>
          {copy && <>
            <button type="button" className={s.btnSecondary} disabled={blocked || !!residuePreview} onClick={download}>Export PDB copy</button>
            <button type="button" className={s.btnSecondary} disabled={blocked} onClick={()=>{clearResidue();setCopy(null);setCanvas(null);setBeforeFill(null);setStatus('');document.getElementById(id+'-hydrogen')?.focus()}}>Discard preview</button>
          </>}
        </div>
        {copy && <>
          <p role="status">{copy.heavyAtoms} heavy atoms in the copy · Hydrogens: {copy.originalHydrogen} → {copy.outputHydrogen}{copy.trimmedBonds ? ` · ${copy.trimmedBonds} hydrogen connectivity entries removed` : ''}</p>
          <details className={css.scenes}>
            <summary>Replace a residue</summary>
            <section className={css.sceneBody} aria-label="Residue replacement">
              <p>Preview a standard amino acid or a DNA/RNA base in the copy. Backbone heavy atoms stay fixed; the selected residue loses its hydrogens. Review the result before use; it is not a relaxed or docking-ready structure.</p>
              {copy.atoms.length > 5000 || copy.pdb.length > 1000000 ? <p>Replacement is limited to 5,000 atoms and a 1 MB PDB copy.</p>
                : !choices.length ? <p>No supported residue anchors were found.</p> : <>
                  {draft && <p>Undo the current atom move before replacing a residue.</p>}
                  <div className={css.sceneFields}>
                    <div className={s.formGroup}>
                      <label className={s.label} htmlFor={id+'-residue'}>Residue to replace</label>
                      <select ref={residueSelect} id={id+'-residue'} className={s.select} value={residue} disabled={blocked || !!residuePreview || !!draft}
                        onChange={event => { setResidue(event.target.value); setReplacement(''); setResidueError('') }}>
                        <option value="">Choose a residue</option>
                        {choices.map(row => <option key={row.serial} value={row.serial}>{row.label}</option>)}
                      </select>
                    </div>
                    <div className={s.formGroup}>
                      <label className={s.label} htmlFor={id+'-replacement'}>Replacement</label>
                      <select id={id+'-replacement'} className={s.select} value={replacement}
                        disabled={blocked || !selectedResidue || !!residuePreview || !!draft}
                        onChange={event => { setReplacement(event.target.value); setResidueError('') }}>
                        <option value="">Choose replacement</option>
                        {selectedResidue?.choices.map(target => <option key={target}>{target}</option>)}
                      </select>
                    </div>
                  </div>
                  <div className={css.sceneActions}>
                    {!residuePreview ? <button type="button" className={s.btnSecondary} disabled={blocked || !replacement || !!draft}
                      onClick={() => void previewResidue()}>Preview residue replacement</button> : <>
                      <button ref={applyButton} type="button" className={s.btnPrimary} disabled={blocked} onClick={applyResidue}>Apply to copy</button>
                      <button type="button" className={s.btnSecondary} onClick={() => {
                        setCanvas(null); setResiduePreview(null)
                        requestAnimationFrame(()=>document.getElementById(id+'-replacement')?.focus())
                      }}>Cancel residue preview</button>
                    </>}
                    {priorResidue && !residuePreview && !draft && <button type="button" className={s.btnSecondary} disabled={blocked}
                      onClick={() => { setCopy(priorResidue); clearResidue(); setCanvas(null); setStatus('Undid residue replacement.'); residueSelect.current?.focus() }}>Undo residue replacement</button>}
                  </div>
                </>}
              {residuePending && <p role="status">Building residue preview…</p>}
              {residuePreview && <p role="status">{residuePreview.source} → {residuePreview.target} · {residuePreview.removed_atoms} atoms replaced by {residuePreview.added_atoms} heavy atoms.
                {residuePreview.minimum_clearance != null && ` Closest checked nonbonded distance: ${residuePreview.minimum_clearance.toFixed(2)} Å.`}</p>}
              {residueError && <p role="alert" className={css.sceneError}>{residueError}</p>}
            </section>
          </details>
          <details className={css.scenes}>
            <summary>Fill hydrogens at one atom</summary>
            <div className={css.sceneBody}>
              <p>RDKit uses the inferred valence of the selected atom. Review the result; this does not assign a pH or protonation state.</p>
              {copy.atoms.length>5000 || copy.pdb.length>1000000 ? <p>Hydrogen filling is limited to 5,000 atoms and a 1 MB PDB copy.</p> : <>
                <div className={s.formGroup}><label className={s.label} htmlFor={id+'-fill'}>Atom to fill</label>
                  <select id={id+'-fill'} className={s.select} value={hydrogenAtom} disabled={blocked} onChange={event=>setHydrogenAtom(event.target.value)}>
                    <option value="">Choose a heavy atom</option>{copy.atoms.filter(atom=>!atom.hydrogen).map(atom=><option key={atom.serial} value={atom.serial}>{atom.label}</option>)}
                  </select></div>
                <div className={css.sceneActions}>
                  <button type="button" className={s.btnSecondary} disabled={blocked || !hydrogenAtom || !!residuePreview} onClick={()=>void fillHydrogens()}>Fill selected atom</button>
                  {beforeFill&&!draft&&!residuePreview&&<button type="button" className={s.btnSecondary} disabled={blocked} onClick={()=>{
                    setCopy(beforeFill.copy);setDraft(beforeFill.draft);setBeforeFill(null);setCanvas(null);setStatus('Undid hydrogen filling.');setError('')
                  }}>Undo hydrogen fill</button>}
                </div>
                {filling&&<p role="status">Adding hydrogens to the copy…</p>}
              </>}
            </div>
          </details>
          <details className={css.scenes} onToggle={event=>setAdjusting(event.currentTarget.open)}>
            <summary>Adjust atom position</summary>
            <div className={css.sceneBody}>
              <p>Select an anchor and a moving atom. Drag the marked handle, or use the arrow keys on Nudge atom. Distance lock preserves the original distance between this pair; it does not optimize the molecule or preserve other bonds.</p>
              <div className={css.sceneFields}>
                <div className={s.formGroup}><label className={s.label} htmlFor={id+'-anchor'}>Anchor atom</label>
                  <select className={s.select} id={id+'-anchor'} value={anchor} disabled={blocked || !!draft} onChange={event=>{setAnchor(event.target.value);setStatus('')}}>
                    <option value="">Choose anchor</option>{copy.atoms.map(atom=><option key={atom.serial} value={atom.serial} disabled={String(atom.serial)===movable}>{atom.label}</option>)}
                  </select></div>
                <div className={s.formGroup}><label className={s.label} htmlFor={id+'-movable'}>Moving atom</label>
                  <select className={s.select} id={id+'-movable'} value={movable} disabled={blocked || !!draft} onChange={event=>{setMovable(event.target.value);setStatus('')}}>
                    <option value="">Choose atom</option>{copy.atoms.map(atom=><option key={atom.serial} value={atom.serial} disabled={String(atom.serial)===anchor}>{atom.label}</option>)}
                  </select></div>
              </div>
              <label><input type="checkbox" checked={locked} onChange={event=>setLocked(event.target.checked)} /> Preserve pair distance</label>
              {distance!==undefined&&<p role="status">Pair distance: {distance.toFixed(3)} Å · Original: {targetLength?.toFixed(3)} Å</p>}
              <div className={css.sceneActions}>
                <button type="button" className={s.btnSecondary} disabled={!fixed||!moving||blocked||!!residuePreview} onKeyDown={event=>{
                  if(!fixed||!moving||!['ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(event.key))return
                  event.preventDefault()
                  const p = [...moving.point] as Point3
                  p[event.key==='ArrowLeft'||event.key==='ArrowRight'?0:1]+=event.key==='ArrowLeft'||event.key==='ArrowDown'?-.1:.1
                  commit(moveAtDistance(fixed.point,p,moving.point,locked?targetLength:undefined))
                }}>Nudge atom</button>
                {draft&&<button type="button" className={s.btnSecondary} disabled={blocked} onClick={()=>{setCanvas(null);setDraft(null);setStatus('Restored the original coordinates in the copy.')}}>Undo atom move</button>}
              </div>
            </div>
          </details>
            <div className={css.copyViewport}>
              <Preview key={policy} data={residuePreview?.pdb??draft?.pdb??copy.pdb} format="pdb" label="Edited PDB preview" height={320} withViewerStyles ligandPreview allowFullscreen={false} onPreviewCanvas={setCanvas} />
              {adjusting&&canvas&&fixed&&moving&&targetLength!==undefined&&targetLength>.001&&!blocked&&!residuePreview&&
                <CopyAtomDrag canvas={canvas} anchor={fixed} movable={moving} length={targetLength} locked={locked} onCommit={commit} />}
            </div>
        </>}
        {status && <p role="status">{status}</p>}
        {error && <p role="alert" className={css.sceneError}>{error}</p>}
      </>}
    </section>
}
