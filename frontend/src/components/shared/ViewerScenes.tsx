import { useEffect, useId, useRef, useState } from 'react'
import { Vec3 } from 'molstar/lib/mol-math/linear-algebra/3d/vec3'
import type { ViewerSceneSnapshot } from './StructureViewer'
import ViewerTimeline from './ViewerTimeline'
import type { TimelineTools } from './ViewerTimeline'
import type { SavedView as Scene } from './timelineFrames'
import type { CoordinateContext, SceneRecall } from './viewerCoordinates'
import { loadPoseScenes, savePoseScenes } from '@/lib/portableProjects'
import type { PoseSceneList, PortablePoseScene } from '@/lib/portableProjects'
import s from '@/styles/shared.module.css'
import css from './StructureViewer.module.css'

const cameraVector = (value: Vec3): [number, number, number] => [value[0], value[1], value[2]]

type Position = 'end' | 'before' | 'after'
const colors = [
  ['', 'Structure colors'], ['#d05a61', 'Rose'], ['#6386e9', 'Blue'],
  ['#36ae88', 'Jade'], ['#ba891c', 'Amber'],
] as const

type ProjectPose = { project: string; coordinates: Extract<CoordinateContext, {kind: 'project-pose'}>; receptor: string; overlay: string }

async function inputHash(text: string) {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text))
  return Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('')
}

export default function ViewerScenes({ state, busy, tint, onTint, onRestore, onFullRecall, projectPose, ...timeline }: TimelineTools & {
  state: 'empty' | 'loading' | 'error' | 'ready'
  busy: boolean
  tint: string
  onTint: (tint: string) => Promise<void>
  onRestore: (snapshot: ViewerSceneSnapshot, cameraOnly: boolean) => Promise<void>
  onFullRecall?: (scene: SceneRecall) => void
  projectPose?: ProjectPose
}) {
  const field = useId()
  const next = useRef(1)
  const [scenes, setScenes] = useState<Scene[]>([])
  const [selected, setSelected] = useState<number | null>(null)
  const [name, setName] = useState('')
  const [position, setPosition] = useState<Position>('end')
  const [reference, setReference] = useState('')
  const [pending, setPending] = useState(false)
  const [movieBusy, setMovieBusy] = useState(false)
  const [confirmRemove, setConfirmRemove] = useState(false)
  const [status, setStatus] = useState('')
  const [error, setError] = useState('')
  const [catalog, setCatalog] = useState<PoseSceneList | null>(null)
  const [loadingScenes, setLoadingScenes] = useState(false)
  const [reload, setReload] = useState(0)
  const lifetime = useRef<AbortController | null>(null)
  const project = projectPose?.project
  const coordinates = projectPose?.coordinates
  const receptor = projectPose?.receptor, overlay = projectPose?.overlay
  const attemptId = coordinates?.attempt, poseOrdinal = coordinates?.poseOrdinal
  const runId = coordinates?.run, pairId = coordinates?.pair
  const receptorVersion = coordinates?.receptorVersion, ligandVersion = coordinates?.ligandVersion
  const at = scenes.findIndex(row => row.id === selected)
  const current = scenes[at]
  const refIndex = scenes.findIndex(row => String(row.id) === reference)
  const disabled = state !== 'ready' || busy || pending || movieBusy || (!!project && (loadingScenes || !catalog))
  const candidate = name.trim()

  useEffect(() => {
    if (!project || !attemptId || !poseOrdinal || !receptor || !overlay || state !== 'ready') return
    const controller = new AbortController()
    lifetime.current = controller
    setLoadingScenes(true)
    setCatalog(null)
    setError('')
    setStatus('')
    setSelected(null)
    setScenes([])
    setReference('')
    setPosition('end')
    Promise.all([loadPoseScenes(project, {attempt_id: attemptId, source_ordinal: poseOrdinal}, controller.signal),
      inputHash(receptor), inputHash(overlay)]).then(([result, receptorHash, overlayHash]) => {
      if (controller.signal.aborted) return
      const binding = result.binding
      if (binding.run_id !== runId || binding.pair_id !== pairId || binding.receptor_version_id !== receptorVersion ||
        binding.ligand_version_id !== ligandVersion || binding.pose.attempt_id !== attemptId ||
        binding.pose.source_ordinal !== poseOrdinal || binding.receptor_sha256 !== receptorHash || binding.overlay_sha256 !== overlayHash) {
        throw new Error('The loaded Viewer does not match the saved receptor and overlay. Reopen the pose before using its scenes.')
      }
      const restored = result.scenes.map(row => ({id:row.id, name:row.name, snapshot:{
        camera:{ ...row.camera, position:Vec3.create(...row.camera.position),
          target:Vec3.create(...row.camera.target), up:Vec3.create(...row.camera.up) }, tint:row.tint,
        representation:row.representation ?? 'cartoon', portableRepr:row.representation, appearance:[],
      }}))
      next.current = Math.max(0, ...restored.map(row => row.id)) + 1
      setScenes(restored)
      setCatalog(result)
    }).catch((err: Error) => { if (!controller.signal.aborted) setError(err.message) })
      .finally(() => { if (!controller.signal.aborted) setLoadingScenes(false) })
    return () => controller.abort()
  }, [project, attemptId, poseOrdinal, runId, pairId, receptorVersion, ligandVersion, receptor, overlay, state, reload])

  function changeScene(id: number | null) {
    setSelected(id)
    setConfirmRemove(false)
    setError('')
  }

  async function persist(values: Scene[]) {
    if (project && attemptId && poseOrdinal) {
      const controller = lifetime.current
      if (!catalog || !controller || controller.signal.aborted) throw new Error('The saved scene list is not available.')
      const rows: PortablePoseScene[] = values.map(row => {
        const { camera } = row.snapshot
        return { id:row.id, name:row.name, tint:row.snapshot.tint, representation:row.snapshot.portableRepr ?? null,
          camera:{ ...camera, position:cameraVector(camera.position), target:cameraVector(camera.target), up:cameraVector(camera.up) } }
      })
      const updated = await savePoseScenes(project, {attempt_id:attemptId, source_ordinal:poseOrdinal},
        {...catalog, scenes:rows}, controller.signal)
      if (controller.signal.aborted) return false
      setCatalog(updated)
    }
    setScenes(values)
    return true
  }

  async function save(replace: boolean) {
    if (disabled || (replace && !current)) return
    setError('')
    const title = candidate || (replace ? current?.name : '')
    if (!title || scenes.some(row => (!replace || row.id !== selected) && row.name.toLowerCase() === title.toLowerCase())) {
      setError('Use a unique scene name.')
      return
    }
    setPending(true)
    try {
      const snapshot = timeline.onCapture()
      if (replace) {
        if (!await persist(scenes.map(row => row.id === selected ? {...row, name:title, snapshot} : row))) return
      } else {
        if (scenes.length >= 30 || (position !== 'end' && refIndex < 0)) return
        const index = position === 'end' ? scenes.length : refIndex + (position === 'after' ? 1 : 0)
        const id = next.current
        if (!await persist([...scenes.slice(0, index), {id, name:title, snapshot}, ...scenes.slice(index)])) return
        next.current++
        changeScene(id)
      }
      setName('')
      setStatus(replace ? `Updated ${title}.` : `Saved ${title}.`)
    } catch (err) { setError(err instanceof Error ? err.message : 'Could not save the current view.') }
    finally { setPending(false) }
  }

  async function remove() {
    if (disabled || !current) return
    setPending(true)
    setError('')
    try {
      const remaining = scenes.filter(row => row.id !== current.id)
      if (!await persist(remaining)) return
      if (refIndex === at || !remaining.length) { setReference(''); setPosition('end') }
      changeScene(remaining[Math.min(at, remaining.length - 1)]?.id ?? null)
      setStatus(`Removed ${current.name}.`)
      requestAnimationFrame(() => document.getElementById(field + '-name')?.focus())
    } catch (err) { setError(err instanceof Error ? err.message : 'Could not remove this scene.') }
    finally { setPending(false) }
  }

  async function recall(scene: Scene, cameraOnly: boolean) {
    if (disabled) return
    setPending(true)
    setError('')
    try {
      await onRestore(scene.snapshot, cameraOnly)
      if (!cameraOnly) onFullRecall?.({ id: scene.id, name: scene.name })
      changeScene(scene.id)
      setStatus(cameraOnly ? `Restored camera only for ${scene.name}.` : `Restored ${scene.name}.`)
    } catch (err) { setError(err instanceof Error ? err.message : 'Could not restore the saved view.') }
    finally { setPending(false) }
  }

  async function selectTint(color: string) {
    setError('')
    try { await onTint(color) }
    catch (err) { setError(err instanceof Error ? err.message : 'Could not change the structure color.') }
  }

  return <><details className={css.scenes}>
    <summary>Advanced · Scenes</summary>
    <section className={css.sceneBody} aria-label="Viewer scenes">
      <p>{project ? 'Scenes are saved with this exact project pose, receptor and overlay. They travel with the project archive.'
        : 'Save views for this loaded structure and overlay. Scenes are kept in this Viewer session, not in your project file.'}</p>
      {loadingScenes && <p role="status">Loading saved project scenes…</p>}
      {project && error && <button type="button" className={s.btnSecondary} disabled={pending || busy || movieBusy}
        onClick={() => setReload(value => value + 1)}>Reload saved scenes</button>}
      {state !== 'ready' ? <p role="status">{{
        empty:'Load a structure before saving scenes.',
        loading:'Wait for the structure to finish loading.',
        error:'The structure could not be displayed. Load another structure to use scenes.',
      }[state]}</p> : <>
        <div className={css.sceneFields}>
          <div className={s.formGroup}>
            <label className={s.label} htmlFor={field + '-color'}>View color</label>
            <select id={field + '-color'} className={s.select} value={tint} disabled={disabled}
              onChange={event => void selectTint(event.target.value)}>
              {colors.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select>
          </div>
          <div className={s.formGroup}>
            <label className={s.label} htmlFor={field + '-saved'}>Saved scene</label>
            <select id={field + '-saved'} className={s.select} value={selected ?? ''} disabled={disabled || !scenes.length}
              onChange={event => changeScene(event.target.value ? Number(event.target.value) : null)}>
              <option value="">Choose a scene</option>
              {scenes.map((row, index) => <option key={row.id} value={row.id}>{index + 1}. {row.name}</option>)}
            </select>
          </div>
        </div>
        {current ? <div className={css.sceneActions}>
          <button type="button" className={s.btnSecondary} disabled={disabled || at <= 0} onClick={() => void recall(scenes[at - 1], false)}>Previous scene</button>
          <button type="button" className={s.btnSecondary} disabled={disabled || at >= scenes.length - 1} onClick={() => void recall(scenes[at + 1], false)}>Next scene</button>
          <button type="button" className={s.btnSecondary} disabled={disabled} onClick={() => void recall(current, false)}>Restore scene</button>
          <button type="button" className={s.btnSecondary} disabled={disabled} onClick={() => void recall(current, true)}>Restore camera only</button>
        </div> : (!project || catalog) && <p>{scenes.length ? 'Select a scene to restore it.' : 'No scenes saved yet.'}</p>}
        <div className={css.sceneFields}>
          <div className={s.formGroup}>
            <label className={s.label} htmlFor={field + '-name'}>Scene name</label>
            <input id={field + '-name'} className={s.input} maxLength={64} value={name} disabled={disabled}
              onChange={event => setName(event.target.value)} placeholder={current?.name ?? 'e.g. Binding pocket'} />
          </div>
          {!!scenes.length && <div className={s.formGroup}>
            <label className={s.label} htmlFor={field + '-position'}>Insert position</label>
            <select id={field + '-position'} className={s.select} value={position} disabled={disabled}
              onChange={event => setPosition(event.target.value as Position)}>
              <option value="end">At end</option><option value="before">Before a scene</option><option value="after">After a scene</option>
            </select>
          </div>}
          {position !== 'end' && !!scenes.length && <div className={s.formGroup}>
            <label className={s.label} htmlFor={field + '-reference'}>Reference scene</label>
            <select id={field + '-reference'} className={s.select} value={reference} disabled={disabled}
              onChange={event => setReference(event.target.value)}>
              <option value="">Choose a reference</option>
              {scenes.map(row => <option key={row.id} value={row.id}>{row.name}</option>)}
            </select>
          </div>}
        </div>
        <div className={css.sceneActions}>
          <button type="button" className={s.btnPrimary}
            disabled={disabled || !candidate || scenes.length >= 30 || (position !== 'end' && refIndex < 0)}
            onClick={() => void save(false)}>Save new scene</button>
          {current && <>
            <button type="button" className={s.btnSecondary} disabled={disabled} onClick={() => void save(true)}>Update selected scene</button>
            <button type="button" className={s.btnSecondary} disabled={disabled}
              onClick={() => setConfirmRemove(!confirmRemove)}>Remove selected scene</button>
          </>}
        </div>
        {current && confirmRemove && <div className={css.sceneActions}>
          <span>Remove “{current.name}” from {project ? 'this project pose' : 'this Viewer session'}?</span>
          <button type="button" className={s.btnSecondary} disabled={disabled} onClick={() => void remove()}>Confirm removal</button>
          <button type="button" className={s.btnSecondary} onClick={() => setConfirmRemove(false)}>Cancel</button>
        </div>}
        {scenes.length >= 30 && <p>Remove a saved scene before adding another (30 per view).</p>}
        {busy && <p role="status">Pause rotation or wait for the view to finish updating.</p>}
        {status && <p role="status">{status}</p>}
        {error && <p className={css.sceneError} role="alert">{error}</p>}
      </>}
    </section>
  </details><ViewerTimeline {...timeline} scenes={scenes} state={state} busy={busy || pending} onMovieBusy={active => {
    setMovieBusy(active)
    timeline.onMovieBusy(active)
  }} /></>
}
