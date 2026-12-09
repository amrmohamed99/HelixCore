import { useId, useState } from 'react'
import type { ReactNode } from 'react'
import type { Canvas3D } from 'molstar/lib/mol-canvas3d/canvas3d'
import type { Color } from 'molstar/lib/mol-util/color'
import s from '@/styles/shared.module.css'
import css from './StructureViewer.module.css'
import ViewerCameraTools from './ViewerCameraTools'

type State = 'empty' | 'loading' | 'error' | 'ready'
type Settings = {
  projection: Canvas3D['props']['camera']['mode']
  background: Color
  fog: Canvas3D['props']['cameraFog']
  antialiasing: Canvas3D['props']['postprocessing']['antialiasing']
  resetDuration: number
}

function readSettings(canvas: Canvas3D): Settings {
  const props = canvas.props
  return {
    projection: props.camera.mode, background: props.renderer.backgroundColor,
    fog: structuredClone(props.cameraFog), antialiasing: structuredClone(props.postprocessing.antialiasing),
    resetDuration: props.cameraResetDurationMs,
  }
}

function DisplayControls({ canvas, disabled }: {canvas: Canvas3D; disabled: boolean}) {
  const id = useId()
  const [defaults] = useState(() => readSettings(canvas))
  const [values, setValues] = useState(defaults)
  const [changing, setChanging] = useState(false)
  const [error, setError] = useState('')

  function apply(patch: Partial<Settings>) {
    const next = {...values, ...patch}
    canvas.setProps({
      camera: {mode: next.projection}, renderer: {backgroundColor: next.background},
      cameraFog: structuredClone(next.fog), postprocessing: {antialiasing: structuredClone(next.antialiasing)},
      cameraResetDurationMs: next.resetDuration,
    })
    setValues(next)
    setError('')
  }

  async function setSmoothing(name: Settings['antialiasing']['name']) {
    if (name === values.antialiasing.name) return
    if (name === 'off') { apply({antialiasing: {name, params: {}}}); return }
    setChanging(true)
    try {
      const { FxaaParams, SmaaParams, ParamDefinition } = await import('./molstarRuntime')
      apply({antialiasing: name === 'fxaa' ? {name, params: ParamDefinition.getDefaultValues(FxaaParams)}
        : {name, params: ParamDefinition.getDefaultValues(SmaaParams)}})
    } catch { setError('Could not change edge smoothing. Try again.') }
    finally { setChanging(false) }
  }

  return <>
    <p>These settings affect the live canvas for this Viewer session. They do not change the structure file or your docking results.</p>
    <div className={css.sceneFields}>
      <div className={s.formGroup}><label className={s.label} htmlFor={id+'-projection'}>Projection</label>
        <select className={s.select} id={id+'-projection'} value={values.projection} disabled={disabled || changing}
          onChange={event => apply({projection: event.target.value as Settings['projection']})}>
          <option value="perspective">Perspective</option><option value="orthographic">Orthographic</option>
        </select></div>
      <div className={s.formGroup}><label className={s.label} htmlFor={id+'-background'}>Canvas background</label>
        <input className={css.displayColor} id={id+'-background'} type="color" disabled={disabled || changing}
          value={'#'+values.background.toString(16).padStart(6,'0')}
          onChange={event => apply({background: Number.parseInt(event.target.value.slice(1),16) as Color})} /></div>
      <div className={s.formGroup}><label className={s.label} htmlFor={id+'-aa'}>Edge smoothing</label>
        <select className={s.select} id={id+'-aa'} value={values.antialiasing.name} disabled={disabled || changing}
          onChange={event => void setSmoothing(event.target.value as Settings['antialiasing']['name'])}>
          <option value="off">Off</option><option value="fxaa">Fast (FXAA)</option><option value="smaa">Sharper (SMAA)</option>
        </select></div>
      <div className={s.formGroup}><label className={s.label} htmlFor={id+'-fog'}>Depth fog</label>
        <select className={s.select} id={id+'-fog'} value={values.fog.name} disabled={disabled || changing}
          onChange={event => apply({fog: event.target.value === 'on'
            ? (defaults.fog.name === 'on' ? defaults.fog : {name:'on', params:{intensity:15}})
            : {name:'off', params:{}}})}>
          <option value="on">On</option><option value="off">Off</option>
        </select></div>
      {values.fog.name === 'on' && <div className={s.formGroup}>
        <label className={s.label} htmlFor={id+'-fog-intensity'}>Fog strength · {values.fog.params.intensity}</label>
        <input id={id+'-fog-intensity'} type="range" min={1} max={100} step={1} value={values.fog.params.intensity}
          disabled={disabled || changing} onChange={event => apply({fog:{name:'on',params:{intensity:Number(event.target.value)}}})} />
      </div>}
      <div className={s.formGroup}><label className={s.label} htmlFor={id+'-easing'}>Reset camera transition</label>
        <select className={s.select} id={id+'-easing'} value={values.resetDuration} disabled={disabled || changing}
          onChange={event => apply({resetDuration:Number(event.target.value)})}>
          {[...new Set([0, defaults.resetDuration, 750])].sort((a,b)=>a-b).map(ms =>
            <option key={ms} value={ms}>{ms === 0 ? 'Instant' : `${ms} ms`}{ms === defaults.resetDuration ? ' (default)' : ''}</option>)}
        </select></div>
    </div>
    <div className={css.sceneActions}>
      <button type="button" className={s.btnSecondary} disabled={disabled || changing || values === defaults}
        onClick={() => { apply(defaults); setValues(defaults) }}>Restore display defaults</button>
    </div>
    {error && <p className={css.sceneError} role="alert">{error}</p>}
    <ViewerCameraTools canvas={canvas} disabled={disabled || changing} />
  </>
}

export default function ViewerDisplay({ state, canvas, busy, children }: {
  state: State; canvas?: Canvas3D; busy: boolean; children?:ReactNode
}) {
  const [opened,setOpened] = useState(false)
  return <details className={css.scenes} onToggle={event=>{if(event.currentTarget.open)setOpened(true)}}>
    <summary>Advanced · Display</summary>
    <section className={css.sceneBody} aria-label="Display settings">
      {state === 'ready' && canvas ? <><DisplayControls canvas={canvas} disabled={busy} />{opened && children}</> :
        <p role="status">{{empty:'Load a structure to adjust its display.', loading:'Wait for the structure to finish loading.',
          error:'Load another structure to adjust its display.', ready:'The structure canvas is starting.'}[state]}</p>}
    </section>
  </details>
}
