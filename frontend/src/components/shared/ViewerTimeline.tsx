import { useEffect, useId, useMemo, useRef, useState } from 'react'
import { triggerDownload } from '@/lib/export'
import type { RetainViewerExport } from '@/lib/portableProjects'
import s from '@/styles/shared.module.css'
import css from './StructureViewer.module.css'
import type { ViewerSceneSnapshot } from './StructureViewer'
import { isModelMotion, isSceneMotion, makeTimeline, MAX_TIMELINE_FRAMES, motionLabels, programLength } from './timelineFrames'
import type { Motion, Program, SavedView, TimelineFrame } from './timelineFrames'

type Availability = 'ready' | 'empty' | 'loading' | 'error'
type Run = 'seek' | 'play' | 'export'
const tick = () => new Promise<void>(resolve => requestAnimationFrame(() => resolve()))
const wait = (ms: number) => new Promise<void>(resolve => setTimeout(resolve, ms))
const statusMessage = {
  empty: 'Load a structure to start a timeline.', loading: 'Wait for the structure to finish loading.',
  error: 'Load another structure to use the timeline.',
}

export interface TimelineTools {
  modelCount: number
  onCapture: () => ViewerSceneSnapshot
  onMovieBusy: (active: boolean) => void
  onFrame: (frame: TimelineFrame, cameraOnly: boolean) => Promise<void>
  onPng: () => Promise<Uint8Array<ArrayBuffer>>
  onRetain?: RetainViewerExport
}

export default function ViewerTimeline({ state, busy, scenes, modelCount, onCapture, onMovieBusy, onFrame, onPng, onRetain }: TimelineTools & {
  state: Availability; busy: boolean; scenes: SavedView[]
}) {
  const field = useId()
  const next = useRef(1)
  const active = useRef<AbortController | null>(null)
  const mounted = useRef(false)
  const [programs, setPrograms] = useState<Program[]>([])
  const [selected, select] = useState<number | null>(null)
  const [motion, setMotion] = useState<Motion>('orbit')
  const [frameCount, setFrameCount] = useState('24')
  const [angle, setAngle] = useState('360')
  const [fps, setFps] = useState('12')
  const [index, setIndex] = useState(0)
  const [run, setRun] = useState<Run | null>(null)
  const [status, setStatus] = useState('')
  const [error, setError] = useState('')
  const at = programs.findIndex(program => program.id === selected)
  const cameraMotion = !isModelMotion(motion) && !isSceneMotion(motion)
  const validRate = Number.isInteger(Number(fps)) && Number(fps) >= 2 && Number(fps) <= 24
  const validOptions = cameraMotion ? Number.isInteger(Number(frameCount)) && Number(frameCount) >= 4 && Number(frameCount) <= 120 && Number(angle) >= 1 && Number(angle) <= 360 :
    isModelMotion(motion) ? modelCount >= 2 : scenes.length >= 2
  const total = programs.reduce((sum, program) => sum + programLength(program, scenes, modelCount), 0)
  const frames = useMemo(() => total <= MAX_TIMELINE_FRAMES ? makeTimeline(programs, scenes, modelCount) : [], [programs, scenes, modelCount, total])
  const frameIndex = Math.max(0, Math.min(index, frames.length - 1))
  const disabled = busy || run !== null

  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false; active.current?.abort() }
  }, [])

  function chooseMotion(value: Motion) {
    setMotion(value)
    setAngle(value === 'rock' || value === 'nutation' ? '25' : '360')
  }

  function chooseProgram(program: Program | undefined) {
    select(program?.id ?? null)
    setError('')
    if (!program) return
    setMotion(program.motion)
    setFrameCount(String(program.frames))
    setAngle(String(program.angle))
  }

  function saveProgram(replace: boolean) {
    if (disabled || !validOptions) return
    setError('')
    try {
      const program = { id:replace ? programs[at].id : next.current++, motion,
        frames:Number(frameCount) || 24, angle:Number(angle) || 360, base:onCapture() }
      const updated = replace ? programs.map((row, position) => position === at ? program : row) : [...programs, program]
      if (updated.reduce((sum, row) => sum + programLength(row, scenes, modelCount), 0) > MAX_TIMELINE_FRAMES) {
        setError(`A timeline can contain up to ${MAX_TIMELINE_FRAMES} frames.`)
        return
      }
      setPrograms(updated)
      select(program.id)
      setIndex(0)
      setStatus(replace ? 'Updated program from the current view.' : 'Added program to the timeline.')
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not capture this view.') }
  }

  function moveProgram(offset: -1 | 1) {
    const to = at + offset
    if (at < 0 || to < 0 || to >= programs.length) return
    const updated = [...programs]
    ;[updated[at], updated[to]] = [updated[to], updated[at]]
    setPrograms(updated)
    setIndex(0)
    setStatus(`Moved program to position ${to + 1}.`)
  }

  async function operate(kind: Run, start: number, retain = false) {
    if (active.current || busy || !frames.length || (kind !== 'seek' && !validRate)) return
    const controller = new AbortController()
    active.current = controller
    setRun(kind)
    onMovieBusy(true)
    setError('')
    setStatus('')
    let original: ViewerSceneSnapshot | undefined
    try {
      if (kind === 'export') original = onCapture()
      const pngs: Record<string, Uint8Array<ArrayBuffer>> = {}
      const step = 1000 / Number(fps)
      let previous: TimelineFrame | undefined
      for (let i = start; i < (kind === 'seek' ? start + 1 : frames.length); i += 1) {
        if (controller.signal.aborted) break
        const clock = performance.now(), frame = frames[i]
        // Random access and program boundaries reconstruct appearance; adjacent
        // frames of the same camera program only touch the camera.
        const sameAppearance = previous?.snapshot.appearance === frame.snapshot.appearance
        await onFrame(frame, sameAppearance)
        if (controller.signal.aborted) break
        previous = frame
        setIndex(i)
        if (kind === 'play') await wait(Math.max(0, step - (performance.now() - clock)))
        if (kind === 'export') {
          await tick()
          if (controller.signal.aborted) break
          pngs[`frame-${String(i+1).padStart(4, '0')}.png`] = await onPng()
        }
      }
      if (kind === 'export' && !controller.signal.aborted) {
        pngs['timeline.json'] = new TextEncoder().encode(JSON.stringify({
          schema: 'helix.viewer-frame-sequence/1', fps: Number(fps), width:480, height:320,
          frames: frames.map((frame, i) => ({ file:`frame-${String(i+1).padStart(4, '0')}.png`, label:frame.label,
            ...(frame.model === undefined ? {} : {model: frame.model+1}) })),
        }, null, 2))
        const { Zip } = await import('./molstarRuntime')
        const archive = await Zip(pngs, true).run()
        if (!controller.signal.aborted) {
          const blob = new Blob([archive], {type:'application/zip'})
          if (retain && onRetain) await onRetain('frames', blob, controller.signal)
          else triggerDownload(blob, 'helix-viewer-frames.zip')
          setStatus(retain ? `Saved ${frames.length} PNG frames to project.` : `Exported ${frames.length} PNG frames.`)
        }
      } else if (kind === 'play' && !controller.signal.aborted) setStatus('Playback complete.')
    } catch (reason) {
      if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : 'The timeline could not finish.')
    } finally {
      if (mounted.current) {
        if (original) {
          try { await onFrame({snapshot:original,label:'Original view',model:original.modelIndex},false); if (mounted.current) setIndex(frameIndex) }
          catch { if (mounted.current) setError('The view could not be restored after export.') }
        }
        if (mounted.current) {
          if (controller.signal.aborted) setStatus(kind === 'play' ? 'Playback paused.' : 'Frame export cancelled.')
          setRun(null)
          onMovieBusy(false)
        }
      }
      active.current = null
    }
  }

  return <details className={css.scenes}>
    <summary>Advanced · Timeline</summary>
    <section className={css.sceneBody} aria-label="Viewer timeline">
      {state !== 'ready' ? <p role="status">{statusMessage[state]}</p> : <>
        <p>Sequence camera motions, saved scenes, or models from the loaded structure. The timeline stays in this Viewer session.</p>
        <div className={css.sceneFields}>
          <div className={s.formGroup}>
            <label className={s.label} htmlFor={field+'-program'}>Motion</label>
            <select id={field+'-program'} className={s.select} value={motion} disabled={disabled} onChange={event => chooseMotion(event.target.value as Motion)}>
              {(Object.entries(motionLabels) as [Motion, string][]).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
            </select>
          </div>
          {cameraMotion && <>
            <div className={s.formGroup}><label className={s.label} htmlFor={field+'-frames'}>Frames (4–120)</label>
              <input id={field+'-frames'} type="number" className={s.input} min={4} max={120} value={frameCount} disabled={disabled} onChange={e => setFrameCount(e.target.value)} /></div>
            <div className={s.formGroup}><label className={s.label} htmlFor={field+'-angle'}>Angle (°)</label>
              <input id={field+'-angle'} type="number" className={s.input} min={1} max={360} value={angle} disabled={disabled} onChange={e => setAngle(e.target.value)} /></div>
          </>}
        </div>
        {isSceneMotion(motion) && scenes.length < 2 && <p>Save at least two scenes to sequence them.</p>}
        {isModelMotion(motion) && modelCount < 2 && <p>Load a structure with at least two models to sequence them.</p>}
        <div className={css.sceneActions}>
          <button type="button" className={s.btnPrimary} disabled={disabled || !validOptions} onClick={() => saveProgram(false)}>Add program</button>
          {at >= 0 && <button type="button" className={s.btnSecondary} disabled={disabled || !validOptions} onClick={() => saveProgram(true)}>Update selected from view</button>}
        </div>
        {programs.length ? <>
          <div className={css.sceneFields}>
            <div className={s.formGroup}><label className={s.label} htmlFor={field+'-sequence'}>Program order</label>
              <select id={field+'-sequence'} className={s.select} value={selected ?? ''} disabled={disabled} onChange={e => chooseProgram(programs.find(p => p.id === Number(e.target.value)))}>
                <option value="">Choose a program</option>
                {programs.map((program, i) => <option key={program.id} value={program.id}>{i+1}. {motionLabels[program.motion]} · {programLength(program, scenes, modelCount)} frames</option>)}
              </select></div>
            <div className={s.formGroup}><label className={s.label} htmlFor={field+'-fps'}>Frames per second (2–24)</label>
              <input id={field+'-fps'} type="number" className={s.input} min={2} max={24} value={fps} disabled={disabled} onChange={e => setFps(e.target.value)} /></div>
          </div>
          {at >= 0 && <div className={css.sceneActions}>
            <button type="button" className={s.btnSecondary} disabled={disabled || at === 0} onClick={() => moveProgram(-1)}>Move earlier</button>
            <button type="button" className={s.btnSecondary} disabled={disabled || at === programs.length-1} onClick={() => moveProgram(1)}>Move later</button>
            <button type="button" className={s.btnSecondary} disabled={disabled} onClick={() => {
              const remaining = programs.filter(program => program.id !== selected)
              setPrograms(remaining); chooseProgram(remaining[Math.min(at, remaining.length-1)]); setIndex(0); setStatus('Removed program.')
              document.getElementById(field+'-program')?.focus()
            }}>Remove selected program</button>
          </div>}
          {total > MAX_TIMELINE_FRAMES && <p role="alert">Remove programs to bring the timeline below {MAX_TIMELINE_FRAMES + 1} frames.</p>}
          {!!frames.length && <div className={css.sceneScrubber}>
            <label className={s.label} htmlFor={field+'-frame'}>Frame {frameIndex+1} / {frames.length} · {frames[frameIndex].label}</label>
            <input id={field+'-frame'} type="range" min={1} max={frames.length} value={frameIndex+1} disabled={run !== 'seek' && disabled}
              aria-valuetext={`${frameIndex+1} of ${frames.length}: ${frames[frameIndex].label}`} onChange={e => void operate('seek', Number(e.target.value)-1)} />
          </div>}
          <div className={css.sceneActions}>
            <button type="button" className={s.btnPrimary} disabled={run !== 'play' && (disabled || !validRate || !frames.length)} onClick={() => {
              if (run === 'play') active.current?.abort()
              else void operate('play', frameIndex === frames.length-1 ? 0 : frameIndex)
            }}>{run === 'play' ? 'Pause' : 'Play'}</button>
            <button type="button" className={s.btnSecondary} disabled={run !== 'export' && (disabled || !validRate || !frames.length)} onClick={() => {
              if (run === 'export') active.current?.abort()
              else void operate('export',0)
            }}>{run === 'export' ? 'Cancel export' : 'Export PNG frames'}</button>
            {onRetain && <button type="button" className={s.btnSecondary} disabled={disabled || !validRate || !frames.length}
              onClick={() => void operate('export', 0, true)}>Save PNG frames to project</button>}
          </div>
          {run === 'export' && <p role="status">Rendering PNG frames…</p>}
        </> : <p>No timeline programs yet.</p>}
        {status && <p role="status">{status}</p>}
        {error && <p role="alert" className={css.sceneError}>{error}</p>}
      </>}
    </section>
  </details>
}
