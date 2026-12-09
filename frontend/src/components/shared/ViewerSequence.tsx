import { useEffect, useId, useMemo, useState } from 'react'
import type { KeyboardEvent } from 'react'
import type { PluginContext } from 'molstar/lib/mol-plugin/context'
import type { Structure } from 'molstar/lib/mol-model/structure'
import { buildViewerChains, numberingGaps, residueNumber, sequenceLoci } from './sequenceIndex'
import type { GapMode, SequenceAtom, SequenceRuntime } from './sequenceIndex'
import type { AtomLoci } from './inspectAtoms'
import css from './StructureViewer.module.css'
import s from '@/styles/shared.module.css'

type ViewState = 'empty' | 'loading' | 'error' | 'ready'
type Format = 'code' | 'name' | 'atom' | 'chain' | 'model'
type Row = {ref: string; name: string; data: Structure; frame: number; frames: number}
type Pick = {key: string; title: string; loci: AtomLoci; atoms: readonly SequenceAtom[]}
const PAGE_SIZE = 48
const noObjects: Row[] = []

function SequenceControls({ api, plugin, busy, onModel }: {
  api: SequenceRuntime; plugin: PluginContext; busy: boolean; onModel: (ref: string, frame: number) => Promise<void>
}) {
  const id = useId()
  const [objects,setObjects] = useState(noObjects)
  const [objectKey,setObjectKey] = useState('')
  const [chainKey,setChainKey] = useState('')
  const [residueKey,setResidueKey] = useState<number>()
  const [format,setFormat] = useState<Format>('code')
  const [gaps,setGaps] = useState<GapMode>('compact')
  const [numbered,setNumbered] = useState(true)
  const [page,setPage] = useState(0)
  const [pick,setPick] = useState<Pick>()
  const [error,setError] = useState('')
  const [switching,setSwitching] = useState(false)

  useEffect(() => {
    const hierarchy = plugin.managers.structure.hierarchy
    const update = () => {
      const next: Row[] = []
      for (const entry of hierarchy.current.structures) {
        const structure = (entry.transform?.cell.obj ?? entry.cell.obj)?.data
        if (!structure) continue
        next.push({ref: entry.cell.transform.ref, name: entry.model?.trajectory?.cell.obj?.label || entry.cell.obj?.label || 'Structure',
          data:structure, frame:Number(entry.model?.cell.params?.values.modelIndex ?? 0),
          frames:entry.model?.trajectory?.cell.obj?.data.frameCount ?? 1})
      }
      setObjects(prev => prev.length === next.length && prev.every((row,i)=>row.ref===next[i].ref && row.data===next[i].data &&
        row.frame===next[i].frame && row.frames===next[i].frames && row.name===next[i].name) ? prev : next)
    }
    const sub = hierarchy.behaviors.selection.subscribe(update)
    const selection = plugin.managers.structure.selection
    const selectionSub = selection.events.changed.subscribe(()=>setPick(current=>current && selection.has(current.loci)?current:undefined))
    return () => { sub.unsubscribe(); selectionSub.unsubscribe() }
  }, [plugin])

  const object = objects.find(row=>row.ref===objectKey) ?? objects[0]
  const structure = object?.data
  const chains = useMemo(()=>structure?buildViewerChains(api,structure):[],[api,structure])
  const chain = chains.find(row=>row.key===chainKey) ?? chains[0]
  const residue = chain?.residues.find(row=>row.key===residueKey) ?? chain?.residues[0]
  const disabled = busy || switching
  const pages = Math.max(1,Math.ceil((chain?.residues.length ?? 0)/PAGE_SIZE))
  const visiblePage = Math.min(page,pages-1)
  const start = visiblePage * PAGE_SIZE
  const chainName = chain ? `Chain ${chain.name}` : ''

  function select(atoms: readonly SequenceAtom[], title: string, key: string) {
    if (!structure || !atoms.length || disabled) return
    const loci = sequenceLoci(api,structure,atoms)
    const selector = plugin.managers.interactivity.lociSelects
    selector.deselectAll()
    selector.select({loci},false)
    if (!plugin.managers.structure.selection.has(loci)) {
      setPick(undefined); setError('Could not apply this selection to the current structure.'); return
    }
    setError('')
    setPick({key,loci,title,atoms})
  }
  async function changeModel(frame: number) {
    if (!object || disabled) return
    setSwitching(true); setError('')
    try { await onModel(object.ref,frame); setPage(0) }
    catch (err) { setError(err instanceof Error ? err.message : 'Could not switch the model.') }
    finally { setSwitching(false) }
  }
  function moveFocus(event: KeyboardEvent<HTMLDivElement>) {
    const keys = ['ArrowLeft','ArrowRight','Home','End']
    if (!keys.includes(event.key) || !(event.target instanceof HTMLButtonElement)) return
    const buttons = [...event.currentTarget.querySelectorAll<HTMLButtonElement>('button:not(:disabled)')]
    const index = buttons.indexOf(event.target)
    if (index < 0) return
    event.preventDefault()
    buttons[event.key==='Home'?0:event.key==='End'?buttons.length-1:
      Math.max(0,Math.min(buttons.length-1,index+(event.key==='ArrowLeft'?-1:1)))]?.focus()
  }

  if (!object) return <p role="status">No atomic structure is available in the canvas.</p>
  return <>
    <p>Browse polymer residues with coordinates in the current structure. Numbering gaps are skipped author numbers, not inferred residues.</p>
    <div className={css.sceneFields}>
      {objects.length>1 && <div className={s.formGroup}><label htmlFor={id+'-object'} className={s.label}>Structure</label>
        <select id={id+'-object'} className={s.select} value={object.ref} disabled={disabled} onChange={e=>{
          setObjectKey(e.target.value);setChainKey('');setPage(0);setResidueKey(undefined)
        }}>{objects.map((row,i)=><option key={row.ref} value={row.ref}>{i+1}. {row.name}</option>)}</select></div>}
      {chain && <div className={s.formGroup}><label htmlFor={id+'-chain'} className={s.label}>Chain</label>
        <select id={id+'-chain'} className={s.select} value={chain.key} disabled={disabled} onChange={e=>{
          setChainKey(e.target.value);setPage(0);setResidueKey(undefined)
        }}>{chains.map((row,i)=><option key={row.key} value={row.key}>{row.name} · {row.residues.length} residues{chains.some(other=>other!==row&&other.name===row.name)?` · ${row.instance} #${i+1}`:''}</option>)}</select></div>}
      <div className={s.formGroup}><label htmlFor={id+'-format'} className={s.label}>View by</label>
        <select id={id+'-format'} className={s.select} value={format} disabled={disabled} onChange={e=>setFormat(e.target.value as Format)}>
          <option value="code">Residue codes</option><option value="name">Residue names</option><option value="atom">Atom names</option>
          <option value="chain">Chains</option><option value="model">Models</option>
        </select></div>
      {chain && (format==='code'||format==='name') && <>
        <div className={s.formGroup}><label htmlFor={id+'-gaps'} className={s.label}>Numbering gaps</label>
          <select id={id+'-gaps'} className={s.select} value={gaps} disabled={disabled} onChange={e=>setGaps(e.target.value as GapMode)}>
            <option value="hide">Hide</option><option value="compact">Compact</option><option value="all">Expanded</option>
          </select></div>
        <div className={s.formGroup}><label htmlFor={id+'-numbers'} className={s.label}>Residue numbers</label>
          <select id={id+'-numbers'} className={s.select} value={numbered?'show':'hide'} disabled={disabled} onChange={e=>setNumbered(e.target.value==='show')}>
            <option value="show">Show</option><option value="hide">Hide</option>
          </select></div>
      </>}
    </div>
    {switching && <p role="status">Switching model…</p>}
    {format === 'model' ? <div className={css.sceneActions}>
      <button className={s.btnSecondary} type="button" disabled={disabled||object.frame<=0} onClick={()=>void changeModel(object.frame-1)}>Previous model</button>
      <p role="status">Model {object.frame+1} of {object.frames}</p>
      <button className={s.btnSecondary} type="button" disabled={disabled||object.frame>=object.frames-1} onClick={()=>void changeModel(object.frame+1)}>Next model</button>
    </div> : !chain ? <p role="status">No polymer residues with coordinates in this structure.</p> :
      format === 'chain' ? <div className={css.sequenceStrip} role="group" aria-label="Available chains" onKeyDown={moveFocus}>
        {chains.map(row=><button type="button" className={css.sequenceToken} key={row.key} disabled={disabled}
          aria-pressed={pick?.key===row.key} onClick={()=>{
            setChainKey(row.key);setPage(0);setResidueKey(undefined)
            select(row.residues.flatMap(res=>res.atoms),`Chain ${row.name} · ${row.instance}`,row.key)
          }}>Chain {row.name}<small>{row.residues.length} residues</small></button>)}
      </div> : <>
        {pages>1 && <div className={css.sceneActions}>
          <button className={s.btnSecondary} type="button" disabled={disabled||visiblePage===0} onClick={()=>setPage(visiblePage-1)}>Previous residues</button>
          <p>Residues {start+1}–{Math.min(start+PAGE_SIZE,chain.residues.length)} of {chain.residues.length}</p>
          <button className={s.btnSecondary} type="button" disabled={disabled||visiblePage===pages-1} onClick={()=>setPage(visiblePage+1)}>Next residues</button>
        </div>}
        <div className={css.sequenceStrip} role="group" aria-label={`${chainName} residues`} onKeyDown={moveFocus}>
          {chain.residues.slice(start,start+PAGE_SIZE).map((row,i)=>{
            const title = `${row.name} ${residueNumber(row)} · ${chainName}`
            const key = `${chain.key}:${row.key}`
            return <div key={row.key} className={css.sequenceItem}>
              {format!=='atom' && numberingGaps(chain.residues[start+i-1],row,gaps).map(gap=><span key={gap.description}
                className={css.sequenceGap} title={gap.description} aria-label={gap.description} role="img">{gap.label}</span>)}
              <button type="button" className={css.sequenceToken} disabled={disabled} title={title} aria-label={title}
                aria-pressed={format==='atom'?residue?.key===row.key:pick?.key===key}
                onClick={()=>{setResidueKey(row.key);if(format!=='atom')select(row.atoms,title,key)}}>
                {format==='code'?row.code:row.name}{(numbered||format==='atom')&&<small>{residueNumber(row)}</small>}
              </button>
            </div>
          })}
        </div>
        {format==='atom' && residue && <div className={css.sequenceStrip} role="group"
          aria-label={`Atoms in ${residue.name} ${residueNumber(residue)}`} onKeyDown={moveFocus}>
          {residue.atoms.map(atom=><button key={atom.key} type="button" className={css.sequenceToken} disabled={disabled}
            aria-pressed={pick?.atoms.length===1&&pick.atoms[0]===atom}
            onClick={()=>select([atom],`${atom.name} · ${residue.name} ${residueNumber(residue)} · ${chainName}`,atom.key)}>{atom.name}</button>)}
        </div>}
      </>}
    {pick && <div className={css.sceneActions}>
      <p role="status" aria-label="Sequence selection">{pick.title} · {pick.atoms.length} {pick.atoms.length===1?'atom':'atoms'} selected
        {pick.atoms.length<=12&&` · Atom IDs: ${pick.atoms.map(atom=>atom.id).join(', ')}`}</p>
      <button type="button" className={s.btnSecondary} disabled={disabled} onClick={()=>{
        plugin.managers.interactivity.lociSelects.deselect({loci:pick.loci},false);setPick(undefined)
      }}>Clear sequence selection</button>
    </div>}
    {error && <p role="alert" className={css.sceneError}>{error}</p>}
  </>
}

export default function ViewerSequence({state,plugin,busy,onModel}: {
  state: ViewState; plugin?: PluginContext; busy: boolean; onModel: (ref: string, frame: number) => Promise<void>
}) {
  const [open,setOpen] = useState(false)
  const [api,setApi] = useState<SequenceRuntime>()
  const [failed,setFailed] = useState(false)
  useEffect(()=>{
    if (!open || state!=='ready' || api || failed) return
    let cancelled = false
    void import('./molstarRuntime').then(runtime=>{if(!cancelled)setApi(runtime)},()=>{if(!cancelled)setFailed(true)})
    return ()=>{cancelled=true}
  },[open,state,api,failed])
  return <details className={css.scenes} onToggle={e=>setOpen(e.currentTarget.open)}>
    <summary>Advanced · Sequence</summary>
    <section className={css.sceneBody} aria-label="Structure sequence">
      {state !== 'ready' || !plugin ? <p role="status">{{empty:'Load a structure to browse its sequence.',
        loading:'Wait for the structure to finish loading.',error:'Load another structure to browse its sequence.',
        ready:'The structure canvas is starting.'}[state]}</p> : api ?
        <SequenceControls api={api} plugin={plugin} busy={busy} onModel={onModel} /> : failed ?
        <p className={css.sceneError} role="alert">Could not open the sequence view. Reopen the structure and try again.</p> :
        <p role="status">Preparing sequence view…</p>}
    </section>
  </details>
}
