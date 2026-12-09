/* Interactive Mol* viewer shared by the structure workbench and workflows. */

import { useCallback, useEffect, useRef, useState } from 'react'
import type { Camera } from 'molstar/lib/mol-canvas3d/camera'
import { Vec3 } from 'molstar/lib/mol-math/linear-algebra/3d/vec3'
import type { Canvas3D } from 'molstar/lib/mol-canvas3d/canvas3d'
import type { Viewer } from 'molstar/lib/apps/viewer/app'
import type { StateTransformer } from 'molstar/lib/mol-state'
import type { StructureRepresentation3D } from 'molstar/lib/mol-plugin-state/transforms/representation'
import ViewerScenes from './ViewerScenes'
import ViewerDensityMap from './ViewerDensityMap'
import type { DensityRecord } from './ViewerDensityMap'
import type { DensityLayer } from './viewerVolume'
import type { TimelineFrame } from './timelineFrames'
import ViewerInspection from './ViewerInspection'
import ViewerDisplay from './ViewerDisplay'
import ViewerFocusDetail from './ViewerFocusDetail'
import type { ViewerNotice } from './ViewerActivity'
import ViewerRepresentationStyle from './ViewerRepresentationStyle'
import type { StylePatch } from './ViewerRepresentationStyle'
import ViewerSequence from './ViewerSequence'
import ViewerComparison from './ViewerComparison'
import ViewerAtomLabels from './ViewerAtomLabels'
import type { ViewerAtomLabel } from './ViewerAtomLabels'
import ViewerEditCopy from './ViewerEditCopy'
import ViewerCoordinateExport from './ViewerCoordinateExport'
import ViewerFigureExport from './ViewerFigureExport'
import { captureViewerFigure } from './viewerFigure'
import { exportViewerCoordinates } from './viewerCoordinates'
import type { CoordinateContext, CoordinateInput, SceneRecall } from './viewerCoordinates'
import { retainViewerExport } from '@/lib/portableProjects'
import type { PoseSceneStyle, RetainViewerExport } from '@/lib/portableProjects'
import { readSegments } from './inspectAtoms'
import type { SegmentIndex } from './inspectAtoms'
import css from './StructureViewer.module.css'

const BASE_URL = 'http://127.0.0.1:8299'
type RepresentationType = 'cartoon' | 'ball-and-stick' | 'spacefill' | 'surface' | 'atoms'
type StructureFormat = 'pdb' | 'pdbqt' | 'mol2' | 'sdf' | 'mol' | 'cif' | 'mmcif'
type RepresentationParams = StateTransformer.Params<StructureRepresentation3D>
export type ViewerSceneSnapshot = {
  camera: Camera.Snapshot
  appearance: { component: string; representations: {
    params: RepresentationParams; hidden: boolean; originalColor?: RepresentationParams['colorTheme']
  }[] }[]
  representation: RepresentationType
  tint: string
  modelIndex?: number
  // Present for the portable pose scene palette; null restores original presets.
  portableRepr?: PoseSceneStyle | null
  // Captured from a live transform on this loaded view; never serialized or imported.
  appearanceTransform?: StructureRepresentation3D
}

export interface StructureViewerProps {
  filePath?: string
  data?: string
  format?: StructureFormat
  height?: number
  label?: string
  showToolbar?: boolean
  allowFullscreen?: boolean
  overlayFilePath?: string
  overlayFormat?: StructureFormat
  overlayData?: string
  focusPoint?: readonly [number, number, number]
  withViewerStyles?: boolean
  ligandPreview?: boolean
  withScenes?: boolean
  projectScenes?: string
  coordinateContext?: CoordinateContext
  onDensityPresence?: (present: boolean) => void
  onPreviewCanvas?: (canvas: Canvas3D | null) => void
  onActivity?: (notice:ViewerNotice) => void
}

function detectFormat(filePath: string): string {
  const ext = filePath.split(/[?#]/)[0].split('.').pop()?.toLowerCase() ?? ''
  const formats: Record<string, string> = {
    pdb: 'pdb', pdbqt: 'pdb', cif: 'mmcif', mcif: 'mmcif', mmcif: 'mmcif',
    mol2: 'mol2', sdf: 'sdf', mol: 'sdf',
  }
  return formats[ext] ?? 'pdb'
}

function normalizeFormat(format?: StructureFormat, path?: string): string {
  if (!format) return path ? detectFormat(path) : 'pdb'
  if (format === 'pdbqt') return 'pdb'
  if (format === 'cif' || format === 'mmcif') return 'mmcif'
  if (format === 'mol') return 'sdf'
  return format
}

export default function StructureViewer({
  filePath, data, format, height = 420, label, showToolbar = true,
  allowFullscreen = true, overlayFilePath, overlayFormat, overlayData, focusPoint, withViewerStyles = false, ligandPreview = false, withScenes = false, projectScenes, coordinateContext, onDensityPresence, onPreviewCanvas, onActivity,
}: StructureViewerProps) {
  const containerRef = useRef<HTMLDivElement>(null)
  const shellRef = useRef<HTMLDivElement>(null)
  const viewerRef = useRef<Viewer | null>(null)
  const initPromiseRef = useRef<Promise<Viewer> | null>(null)
  const generationRef = useRef(0)
  const [loading, setLoading] = useState(Boolean(filePath || data))
  const [error, setError] = useState<string | null>(null)
  const [isFullscreen, setIsFullscreen] = useState(false)
  const [repr, setRepr] = useState<RepresentationType>(ligandPreview ? 'ball-and-stick' : 'cartoon')
  const [showReprMenu, setShowReprMenu] = useState(false)
  const [spinning, setSpinning] = useState(false)
  const [tint, setTint] = useState('')
  const [changingAppearance, setChangingAppearance] = useState(false)
  const [timelineBusy, setTimelineBusy] = useState(false)
  const [modelCount, setModelCount] = useState(1)
  const [atomLabels, setAtomLabels] = useState<ViewerAtomLabel[]>([])
  const editSource = useRef('')
  const segments = useRef(new WeakMap<object, SegmentIndex>())
  const coordinateInputs = useRef<readonly (CoordinateInput | undefined)[]>([])
  const lastSceneRecall = useRef<SceneRecall>(undefined)
  const initialPoseAppearance = useRef<ViewerSceneSnapshot | null>(null)
  const poseRepr = useRef<PoseSceneStyle | null>(null)
  const coordinateEnabled = !!coordinateContext
  const withInspection = withScenes || coordinateEnabled
  const [density, setDensity] = useState<DensityRecord | null>(null)
  const densityLayer = useRef<DensityLayer | null>(null)
  const appearanceBusy = useRef(false)
  const untinted = useRef(new Map<string, RepresentationParams['colorTheme']>())

  useEffect(() => {
    if (containerRef.current) containerRef.current.inert = timelineBusy
  }, [timelineBusy])

  const fetchFileContent = useCallback(async (path: string, signal: AbortSignal) => {
    const response = await fetch(`${BASE_URL}/api/system/structure-file?path=${encodeURIComponent(path)}`, { signal })
    if (!response.ok) throw new Error(`Failed to load structure (${response.status})`)
    return response.text()
  }, [])

  const ensureViewer = useCallback(async () => {
    if (viewerRef.current) return viewerRef.current
    if (initPromiseRef.current) return initPromiseRef.current
    if (!containerRef.current) throw new Error('The 3D viewport is not ready')

    initPromiseRef.current = Promise.all([
      import('./molstarRuntime'),
      withViewerStyles ? import('molstar/build/viewer/molstar.css') : Promise.resolve(),
    ])
      .then(([{ Viewer }]) => Viewer.create(containerRef.current!, {
        layoutIsExpanded: false, layoutShowControls: false, layoutShowRemoteState: false,
        layoutShowSequence: false, layoutShowLog: false, layoutShowLeftPanel: false,
        collapseLeftPanel: true, collapseRightPanel: true, viewportShowControls: false,
        viewportShowExpand: false, viewportShowSettings: false,
        viewportShowSelectionMode: false, viewportShowAnimation: false,
        viewportShowTrajectoryControls: false,
      }))
      .then(viewer => { viewerRef.current = viewer; return viewer })
      .finally(() => { initPromiseRef.current = null })
    return initPromiseRef.current
  }, [withViewerStyles])

  useEffect(() => {
    if (!filePath && !data) { setLoading(false); setError(null); return }
    const generation = ++generationRef.current
    const controller = new AbortController()

    async function load() {
      setLoading(true)
      setError(null)
      setAtomLabels([])
      editSource.current = ''
      coordinateInputs.current = []
      lastSceneRecall.current = undefined
      initialPoseAppearance.current = null
      poseRepr.current = null
      onActivity?.({level:'info',area:'Canvas',message:overlayFilePath||overlayData?'Loading primary structure and overlay…':'Loading the primary structure…'})
      try {
        const [mainContent, overlayContent] = await Promise.all([
          data ? Promise.resolve(data) : fetchFileContent(filePath!, controller.signal),
          overlayData ? Promise.resolve(overlayData)
            : overlayFilePath ? fetchFileContent(overlayFilePath, controller.signal) : Promise.resolve(undefined),
        ])
        if (generation !== generationRef.current) return
        const viewer = await ensureViewer()
        if (generation !== generationRef.current) return
        const previousCamera = onPreviewCanvas && viewer.plugin.canvas3d?.boundingSphereVisible.radius ? viewer.plugin.canvas3d.camera.getSnapshot() : undefined
        await viewer.plugin.clear()
        if (ligandPreview) {
          const builders = viewer.plugin.builders
          const raw = await builders.data.rawData({ data: mainContent, label: label || 'Ligand' })
          const trajectory = await builders.structure.parseTrajectory(raw, normalizeFormat(format, filePath) as any)
          const model = await builders.structure.createModel(trajectory)
          const structure = await builders.structure.createStructure(model)
          const component = await builders.structure.tryCreateComponentStatic(structure, 'all')
          if (!component) throw new Error('No displayable atoms in this ligand')
          await builders.structure.representation.addRepresentation(component, { type: 'ball-and-stick' })
          viewer.plugin.canvas3d?.requestCameraReset()
        } else {
          await viewer.loadStructureFromData(mainContent, normalizeFormat(format, filePath) as any, { dataLabel: label || 'Structure' })
        }
        const primary = viewer.plugin.managers.structure.hierarchy.current.trajectories[0]?.models[0]?.cell.obj?.data
        if ((onActivity || coordinateEnabled) && (!primary || !viewer.plugin.canvas3d)) throw new Error('No coordinate model could be opened in the 3D canvas.')
        if (withInspection && primary) segments.current.set(primary,readSegments(mainContent,normalizeFormat(format,filePath)))
        if (overlayContent) {
          const parsedOverlay = normalizeFormat(overlayFormat, overlayFilePath)
          await viewer.loadStructureFromData(overlayContent, parsedOverlay as any, { dataLabel: 'Ligand or pose overlay' })
          const overlay = viewer.plugin.managers.structure.hierarchy.current.trajectories[1]?.models[0]?.cell.obj?.data
          if ((onActivity || coordinateEnabled) && !overlay) throw new Error('No coordinate model could be read from the overlay.')
          if (withInspection && overlay) segments.current.set(overlay,readSegments(overlayContent,parsedOverlay))
        }
        if (generation === generationRef.current) {
          if (coordinateEnabled) coordinateInputs.current = [
            { text: mainContent, format: format ?? (/\.pdbqt$/i.test(filePath ?? '') ? 'pdbqt' : detectFormat(filePath ?? '')) },
            overlayContent ? { text: overlayContent, format: overlayFormat ?? (/\.pdbqt$/i.test(overlayFilePath ?? '') ? 'pdbqt' : detectFormat(overlayFilePath ?? '')) } : undefined,
          ]
          if (withScenes && (format ?? detectFormat(filePath ?? '')).toLowerCase() === 'pdb' && !/\.pdbqt(?:$|[?#])/i.test(filePath ?? '')) editSource.current = mainContent
          // Finish the initial auto-fit before the first saved frame captures the camera.
          if (withScenes || projectScenes) {
            const canvas = viewer.plugin.canvas3d
            canvas?.requestCameraReset({durationMs:0})
            canvas?.commit(true)
            if (projectScenes) initialPoseAppearance.current = captureScene()
          }
          if (onPreviewCanvas && viewer.plugin.canvas3d) {
            const canvas = viewer.plugin.canvas3d
            canvas.requestCameraReset({snapshot:previousCamera,durationMs:0})
            canvas.commit(true)
            onPreviewCanvas(canvas)
          }
          setModelCount(viewer.plugin.managers.structure.hierarchy.current.trajectories[0]?.cell.obj?.data.frameCount ?? 1)
          setLoading(false)
          onActivity?.({level:'success',area:'Canvas',message:overlayContent?'Primary structure and overlay opened in the 3D canvas.':'Primary structure opened in the 3D canvas.'})
        }
      } catch (loadError) {
        if (controller.signal.aborted || generation !== generationRef.current) return
        const message=loadError instanceof Error ? loadError.message : 'Failed to load 3D structure'
        setError(message)
        onActivity?.({level:'error',area:'Canvas',message})
        setLoading(false)
      }
    }
    void load()
    return () => controller.abort()
  }, [data, ensureViewer, fetchFileContent, filePath, format, label, ligandPreview, overlayFilePath, overlayFormat, overlayData, withScenes, withInspection, coordinateEnabled, onPreviewCanvas,onActivity])

  useEffect(() => () => {
    generationRef.current += 1
    const viewer = viewerRef.current
    viewerRef.current = null
    if (viewer) { try { viewer.plugin.dispose() } catch { /* already disposed */ } }
  }, [])

  useEffect(() => {
    const container = containerRef.current
    if (!container || (!filePath && !data && !density)) return
    const observer = new ResizeObserver(() => viewerRef.current?.plugin.handleResize())
    observer.observe(container)
    return () => observer.disconnect()
  }, [filePath, data, !!density])

  useEffect(() => {
    const syncFullscreen = () => setIsFullscreen(document.fullscreenElement === shellRef.current)
    document.addEventListener('fullscreenchange', syncFullscreen)
    return () => document.removeEventListener('fullscreenchange', syncFullscreen)
  }, [])

  const toggleFullscreen = useCallback(async () => {
    if (document.fullscreenElement) await document.exitFullscreen()
    else await shellRef.current?.requestFullscreen()
  }, [])

  const changeRepresentation = useCallback(async (type: RepresentationType) => {
    setShowReprMenu(false)
    const plugin = viewerRef.current?.plugin
    if (!plugin || appearanceBusy.current) return
    appearanceBusy.current = true
    setChangingAppearance(true)
    const camera = plugin.canvas3d?.camera.getSnapshot()
    const representation = type === 'surface' ? 'gaussian-surface' : type === 'atoms' ? 'spacefill' : type
    const typeParams = type === 'atoms' ? {sizeFactor:.26} : {}
    try {
      if (!withScenes && !projectScenes) {
        for (const structure of plugin.managers.structure.hierarchy.current.structures) {
          for (const component of structure.components) {
            for (const current of [...component.representations]) await plugin.managers.structure.hierarchy.remove([current])
            await plugin.builders.structure.representation.addRepresentation(component.cell, { type: representation })
          }
        }
        setRepr(type)
        return
      }
      const state = plugin.state.data.build()
      let addedFallback = false
      for (const structure of plugin.managers.structure.hierarchy.current.structures) {
        if (!structure.components.some(component => component.representations.length)) {
          // Small coordinate fragments can have no polymer/ligand preset.
          const component = structure.components[0]?.cell ?? await plugin.builders.structure.tryCreateComponentStatic(structure.cell,'all')
          if (component) {
            await plugin.builders.structure.representation.addRepresentation(component,{type:representation,typeParams})
            addedFallback = true
          }
          continue
        }
        for (const component of structure.components) {
          for (const { cell } of component.representations) {
            const params = cell.params!.values as RepresentationParams
            if (params.type.name !== representation || repr !== type)
              state.to(cell.transform.ref).update({ ...params, type: { name: representation, params: typeParams } })
          }
        }
      }
      await state.commit({ revertOnError: true })
      if (camera) plugin.canvas3d?.requestCameraReset({snapshot:addedFallback ? undefined : camera,durationMs:0})
      setRepr(type)
      if (projectScenes) poseRepr.current = type
    } catch (representationError) { console.warn('Representation change failed', representationError) }
    finally { appearanceBusy.current = false; setChangingAppearance(false) }
  }, [withScenes,projectScenes,repr])

  function captureScene(): ViewerSceneSnapshot {
    const plugin = viewerRef.current?.plugin
    if (!plugin?.canvas3d || appearanceBusy.current) throw new Error('The structure view is not ready.')
    const structures = plugin.managers.structure.hierarchy.current.structures
    const appearanceTransform = structures.flatMap(model => model.components)
      .flatMap(component => component.representations)[0]?.cell.transform.transformer as StructureRepresentation3D | undefined
    const mainModel = plugin.managers.structure.hierarchy.current.trajectories[0]?.models[0]
    const modelIndex = mainModel?.cell.params?.values.modelIndex as number | undefined
    return { camera: plugin.canvas3d.camera.getSnapshot(), representation: repr, tint, appearanceTransform, modelIndex,
      portableRepr: projectScenes ? poseRepr.current : undefined,
      appearance: structures.flatMap(model => model.components.map(component => ({
        component: component.cell.transform.ref,
        representations: component.representations.map(({cell}) => ({
          params: structuredClone(cell.params!.values) as RepresentationParams, hidden: !!cell.state.isHidden,
          originalColor: structuredClone(untinted.current.get(cell.transform.ref)),
        })),
      }))),
    }
  }

  async function selectViewerModel(structureRef: string, index: number) {
    const plugin = viewerRef.current?.plugin
    const row = plugin?.managers.structure.hierarchy.current.structures.find(entry=>entry.cell.transform.ref===structureRef)?.model
    const model = row?.cell
    const count = row?.trajectory?.cell.obj?.data.frameCount ?? 1
    if (!plugin || !model || !Number.isInteger(index) || index<0 || index>=count) throw new Error('This model is not available.')
    if ((model.params?.values.modelIndex ?? 0) === index) return
    const sourceSegments = model.obj && segments.current.get(model.obj.data)
    plugin.managers.interactivity.lociSelects.deselectAll()
    await plugin.state.data.build().to(model).update({ ...model.params?.values, modelIndex:index }).commit({revertOnError:true})
    const newModel = plugin.state.data.cells.get(model.transform.ref)?.obj?.data
    if (sourceSegments && newModel) segments.current.set(newModel,sourceSegments)
  }

  async function browseViewerModel(structureRef: string, index: number) {
    const canvas = viewerRef.current?.plugin.canvas3d
    if (!canvas || appearanceBusy.current || timelineBusy) throw new Error('The structure view is busy.')
    const camera = canvas.camera.getSnapshot()
    appearanceBusy.current = true
    setChangingAppearance(true)
    try {
      await selectViewerModel(structureRef,index)
      canvas.commit(true)
      canvas.camera.setState(camera,0)
      canvas.requestDraw()
    } finally { appearanceBusy.current = false; setChangingAppearance(false) }
  }

  async function showTimelineFrame(frame: TimelineFrame, cameraOnly: boolean) {
    const plugin = viewerRef.current?.plugin
    if (!plugin?.canvas3d) throw new Error('The structure view is not ready.')
    const main = plugin.managers.structure.hierarchy.current.trajectories[0]?.models[0]?.structures[0]
    if (main && frame.model !== undefined) await selectViewerModel(main.cell.transform.ref,frame.model)
    await restoreScene(frame.snapshot, cameraOnly)
    // Model and representation edits can queue an automatic fit during canvas
    // commit. Drain that queue before applying the exact timeline camera.
    plugin.canvas3d.commit(true)
    const {mode, fog} = plugin.canvas3d.camera.state
    plugin.canvas3d.camera.setState({ ...frame.snapshot.camera, mode, fog }, 0)
    plugin.canvas3d.requestDraw()
  }

  async function captureTimelinePng() {
    const plugin = viewerRef.current?.plugin
    const helper = plugin?.helpers.viewportScreenshot
    if (!plugin?.canvas3d || !helper) throw new Error('Frame capture is not available.')
    const values = helper.values, cropParams = helper.cropParams, crop = helper.relativeCrop
    try {
      helper.behaviors.values.next({ ...values, resolution: { name: 'custom', params: {width:480,height:320} }, format:{name:'png',params:{}} })
      helper.behaviors.cropParams.next({...cropParams,auto:false})
      helper.resetCrop()
      const uri = await helper.getImageDataUri()
      if (!uri.startsWith('data:image/png;base64,')) throw new Error('The frame could not be encoded as PNG.')
      return Uint8Array.from(atob(uri.slice(uri.indexOf(',') + 1)), character => character.charCodeAt(0))
    } finally {
      helper.behaviors.values.next(values)
      helper.behaviors.cropParams.next(cropParams)
      helper.behaviors.relativeCrop.next(crop)
    }
  }

  async function restoreScene(scene: ViewerSceneSnapshot, cameraOnly: boolean) {
    const plugin = viewerRef.current?.plugin
    const canvas = plugin?.canvas3d
    if (!plugin || !canvas || appearanceBusy.current) throw new Error('The structure view is not ready.')
    const {mode, fog} = canvas.camera.state
    const camera = projectScenes ? scene.camera : { ...scene.camera, mode, fog }
    if (cameraOnly) {
      canvas.camera.setState(camera, 0)
      canvas.requestDraw()
      return
    }
    appearanceBusy.current = true
    setChangingAppearance(true)
    try {
      if (projectScenes) {
        const base = initialPoseAppearance.current
        if (!base || !base.appearance.some(row => row.representations.length)) throw new Error('The project pose view is not ready.')
        const portableRepr = scene.portableRepr ?? null
        const transform = portableRepr === 'surface' ? 'gaussian-surface' : portableRepr === 'atoms' ? 'spacefill' : portableRepr
        const type = transform ? { name: transform, params: portableRepr === 'atoms' ? {sizeFactor:.26} : {} } : null
        scene = { ...scene, representation: portableRepr ?? base.representation, appearanceTransform: base.appearanceTransform,
          appearance: base.appearance.map(row => ({...row, representations: row.representations.map(saved => ({
            ...saved, params: {...saved.params, ...(type ? {type} : {}), ...(scene.tint ? {
              colorTheme: {name:'uniform',params:{value:Number.parseInt(scene.tint.slice(1),16)}},
            } : {})}, originalColor: scene.tint ? saved.params.colorTheme : undefined,
          }))})) }
      }
      const components = new Map(plugin.managers.structure.hierarchy.current.structures.flatMap(
        structure => structure.components.map(component => [component.cell.transform.ref, component] as const)))
      if (components.size !== scene.appearance.length ||
          scene.appearance.some(row => !components.has(row.component))) throw new Error('This scene belongs to another structure view.')
      const state = plugin.state.data.build()
      const originals = new Map<string, RepresentationParams['colorTheme']>()
      for (const row of scene.appearance) {
        const current = components.get(row.component)!
        const retain = current.representations.length === row.representations.length &&
          current.representations.every((value, i) => !!value.cell.state.isHidden === row.representations[i].hidden)
        for (const [index, saved] of row.representations.entries()) {
          const params = structuredClone(saved.params)
          if (!retain && !scene.appearanceTransform) throw new Error('This scene has no restorable representation.')
          const ref = retain ? current.representations[index].cell.transform.ref :
            state.to(row.component).apply(scene.appearanceTransform!, params, {state: {isHidden:saved.hidden}}).ref
          if (retain) state.to(ref).update(params)
          if (saved.originalColor) originals.set(ref, structuredClone(saved.originalColor))
        }
        if (!retain) for (const representation of current.representations) state.delete(representation.cell.transform.ref)
      }
      await state.commit({ revertOnError: true })
      setTint(scene.tint)
      setRepr(scene.representation)
      if (projectScenes) poseRepr.current = scene.portableRepr ?? null
      untinted.current = originals
      // Apply any renderer updates before installing the saved camera.
      canvas.commit(true)
      canvas.camera.setState(camera, 0)
      canvas.requestDraw()
    } finally { appearanceBusy.current = false; setChangingAppearance(false) }
  }

  async function applyTint(next: string) {
    const plugin = viewerRef.current?.plugin
    if (!plugin || appearanceBusy.current) throw new Error('The structure view is not ready.')
    if (next === tint) return
    appearanceBusy.current = true
    setChangingAppearance(true)
    try {
      const state = plugin.state.data.build()
      for (const structure of plugin.managers.structure.hierarchy.current.structures) {
        for (const component of structure.components) {
          for (const {cell} of component.representations) {
            const ref = cell.transform.ref
            const params = cell.params!.values as RepresentationParams
            if (params.colorTheme.name !== 'uniform' && !untinted.current.has(ref))
              untinted.current.set(ref, structuredClone(params.colorTheme))
            const colorTheme = next ? {name:'uniform',params:{value:Number.parseInt(next.slice(1),16)}}
              : untinted.current.get(ref) ?? {name:'element-symbol',params:{}}
            state.to(ref).update({...params, colorTheme})
          }
        }
      }
      await state.commit({revertOnError:true})
      setTint(next)
    } finally { appearanceBusy.current = false; setChangingAppearance(false) }
  }

  async function applyRepresentationStyle(ref: string, type: string, patch: StylePatch) {
    const plugin = viewerRef.current?.plugin
    const canvas = plugin?.canvas3d
    if (!plugin || !canvas || appearanceBusy.current || timelineBusy || spinning) throw new Error('The structure view is busy.')
    const cell = plugin.managers.structure.hierarchy.current.refs.get(ref)
    if (cell?.kind !== 'structure-representation' || cell.cell.state.isHidden || cell.cell.status !== 'ok')
      throw new Error('This representation is no longer available.')
    const params = cell.cell.params?.values as RepresentationParams | undefined
    if (!params || params.type.name!==type) throw new Error('The representation changed. Select it again.')
    const previous = params.type.params
    const {shape,roughness,backfaces,...properties}=patch
    if (properties.alpha!==undefined && (!Number.isFinite(properties.alpha)||properties.alpha<.1||properties.alpha>1))
      throw new Error('Opacity must be between 10% and 100%.')
    if (properties.multipleBonds!==undefined && !('multipleBonds' in previous))
      throw new Error('This representation does not display multiple bonds.')
    if (roughness!==undefined && (!previous.material||!Number.isFinite(roughness)||roughness<0||roughness>1))
      throw new Error('This representation does not support the selected lighting finish.')
    if (backfaces!==undefined && !(type==='gaussian-surface'||type==='molecular-surface'))
      throw new Error('Surface faces can only be changed on a surface.')
    appearanceBusy.current = true
    setChangingAppearance(true)
    const camera = canvas.camera.getSnapshot()
    try {
      let next = {...params,type:{...params.type,params:{...previous,...properties,
        ...(roughness!==undefined ? {material:{...previous.material,roughness}} : {}),
        ...(backfaces!==undefined ? {doubleSided:backfaces,transparentBackfaces:backfaces?'on':'off'} : {}),
      }}}
      if (shape) {
        const data=cell.component.cell.obj?.data
        const name=shape==='surface-wire'?'molecular-surface':shape
        const registry=plugin.representation.structure.registry
        const provider=registry.get(name)
        if (!data || !provider.isApplicable(data)) throw new Error('This representation cannot render the selected layer.')
        const {ParamDefinition}=await import('./molstarRuntime')
        const defaults=ParamDefinition.getDefaultValues(provider.getParams(plugin.representation.structure.themes,data))
        const visuals=shape==='surface-wire'?['molecular-surface-wireframe']:defaults.visuals
        next={...params,type:{name,params:{...defaults,...(visuals?{visuals}:{}),alpha:previous.alpha ?? 1,
          quality:previous.quality === 'custom' ? defaults.quality : previous.quality ?? defaults.quality}},
          sizeTheme:{...provider.defaultSizeTheme,params:provider.defaultSizeTheme.props ?? {}}}
      }
      await plugin.state.data.build().to(ref).update({
        ...next,
      }).commit({revertOnError:true})
      const effective = plugin.state.data.cells.get(ref)?.params?.values.type
      if (!effective || effective.name!==next.type.name ||
          (shape && JSON.stringify(effective.params.visuals)!==JSON.stringify(next.type.params.visuals)) ||
          Object.entries(properties).some(([key,value])=>effective.params[key]!==value) ||
          (roughness!==undefined && effective.params.material?.roughness!==roughness) ||
          (backfaces!==undefined && (effective.params.doubleSided!==backfaces ||
            effective.params.transparentBackfaces!==(backfaces?'on':'off'))))
        throw new Error('The renderer could not apply this style. The previous setting was kept.')
      canvas.commit(true)
      canvas.camera.setState(camera,0)
      canvas.requestDraw()
    } finally { appearanceBusy.current = false; setChangingAppearance(false) }
  }

  const resetCamera = useCallback(() => viewerRef.current?.plugin.managers.camera.reset(), [])

  useEffect(() => {
    if (!loading && !error && focusPoint) {
      viewerRef.current?.plugin.managers.camera.focusSphere(
        { center: Vec3.create(...focusPoint), radius: 3 }, { minRadius: 5, durationMs: 250 },
      )
    }
  }, [loading, error, focusPoint])
  const toggleSpin = useCallback(() => {
    const canvas = viewerRef.current?.plugin.canvas3d
    if (!canvas) return
    const next = !spinning
    setSpinning(next)
    canvas.setProps({ trackball: { animate: next ? { name: 'spin', params: { speed: 1 } } : { name: 'off', params: {} } } })
  }, [spinning])

  const viewerState = !filePath && !data ? 'empty' : loading ? 'loading' : error ? 'error' : 'ready'
  const poseSceneContext = projectScenes && coordinateContext?.kind === 'project-pose' && data && overlayData ?
    {project:projectScenes, coordinates:coordinateContext, receptor:data, overlay:overlayData} : undefined
  const onRetain: RetainViewerExport | undefined = poseSceneContext && (async (kind, blob, signal) => {
    const { project, coordinates, receptor, overlay } = poseSceneContext
    await retainViewerExport(project, coordinates.attempt, coordinates.poseOrdinal, [receptor, overlay], kind, blob, signal)
  })
  const scenes = (withScenes || poseSceneContext) && <ViewerScenes state={viewerState} projectPose={poseSceneContext}
    busy={changingAppearance || spinning} tint={tint} onTint={applyTint} onCapture={captureScene} onRestore={restoreScene}
    onFullRecall={scene => { lastSceneRecall.current = scene }}
    modelCount={modelCount} onMovieBusy={setTimelineBusy} onFrame={showTimelineFrame} onPng={captureTimelinePng} onRetain={onRetain} />
  const inspection = withInspection && <ViewerInspection state={viewerState} plugin={viewerRef.current?.plugin}
    segments={segments.current} busy={timelineBusy || changingAppearance || spinning} labels={atomLabels} onLabels={setAtomLabels} />
  const displayPlugin = viewerRef.current?.plugin
  const displayBusy = timelineBusy || changingAppearance || spinning
  const display = withScenes && <ViewerDisplay state={viewerState} canvas={displayPlugin?.canvas3d} busy={displayBusy}>
    {displayPlugin && <ViewerRepresentationStyle plugin={displayPlugin} disabled={displayBusy} onApply={applyRepresentationStyle} />}
    {displayPlugin && <ViewerFocusDetail plugin={displayPlugin} busy={displayBusy} />}
  </ViewerDisplay>
  const sequence = withScenes && <ViewerSequence state={viewerState} plugin={viewerRef.current?.plugin}
    busy={timelineBusy || changingAppearance || spinning} onModel={browseViewerModel} />
  const compare = withScenes && <ViewerComparison state={viewerState} plugin={displayPlugin} busy={displayBusy} />
  const coordinates = coordinateContext && <ViewerCoordinateExport state={viewerState} busy={timelineBusy || changingAppearance} withSequence={withScenes}
    onRetain={onRetain}
    onExport={(scope, signal) => {
      if (!displayPlugin || displayPlugin.isBusy || appearanceBusy.current) throw new Error('Wait for the Viewer to finish updating, then try again.')
      return exportViewerCoordinates(displayPlugin, scope, coordinateContext, coordinateInputs.current, lastSceneRecall.current, signal)
    }} />
  const figures = coordinateContext && <ViewerFigureExport state={viewerState === 'empty' && density ? 'ready' : viewerState}
    busy={displayBusy} onRetain={onRetain}
    onExport={async (options, signal) => {
      if (!displayPlugin || displayPlugin.isBusy || appearanceBusy.current) throw new Error('Wait for the Viewer to finish updating, then try again.')
      setTimelineBusy(true)
      try { return await captureViewerFigure(displayPlugin, options, signal) }
      finally { if (!signal.aborted) setTimelineBusy(false) }
    }} />
  const copyEditor = withScenes && <ViewerEditCopy revision={generationRef.current} state={viewerState === 'ready' && (!editSource.current || modelCount !== 1) ? 'unsupported' : viewerState}
    source={editSource.current} name={filePath} busy={timelineBusy || changingAppearance || spinning} Preview={StructureViewer} />
  async function fitDensity() {
    const plugin = viewerRef.current?.plugin, layer = densityLayer.current
    if (!plugin || !layer) return
    const { Volume } = await import('./molstarRuntime')
    const sphere = Volume.getBoundingSphere(layer.volume)
    const canvas = plugin.canvas3d
    if (!canvas) return
    // Use a stable angled view so even a planar contour is not presented edge-on.
    const radius = Math.max(1,sphere.radius)
    const focus = canvas.camera.getFocus(sphere.center,radius*1.2,Vec3.create(0,1,0),Vec3.create(0.45,0.30,1))
    canvas.camera.setState({...focus,radiusMax:radius*2},0)
    canvas.requestDraw()
  }
  const maps = withScenes && <ViewerDensityMap record={density} disabled={loading || changingAppearance || timelineBusy} onActivity={onActivity}
    onLoad={async file => {
      const { loadDensityLayer } = await import('./viewerVolume')
      const viewer = await ensureViewer()
      const layer = await loadDensityLayer(viewer.plugin,file)
      if (densityLayer.current) await viewer.plugin.state.data.build().delete(densityLayer.current.root).commit()
      densityLayer.current = layer
      setDensity(layer.record)
      onDensityPresence?.(true)
      if (!filePath && !data) await fitDensity()
      return layer.record
    }}
    onContour={async raw => {
      const viewer = viewerRef.current, layer = densityLayer.current
      if (!viewer || !layer) return
      const { setDensityContour } = await import('./viewerVolume')
      await setDensityContour(viewer.plugin,layer,raw)
      if (raw != null) setDensity({...layer.record,rawLevel:raw})
    }}
    onRemove={async () => {
      const layer = densityLayer.current
      if (!layer) return
      await viewerRef.current?.plugin.state.data.build().delete(layer.root).commit()
      densityLayer.current = null
      setDensity(null)
      onDensityPresence?.(false)
    }}
    onFit={fitDensity} />
  if (!withScenes && !filePath && !data) return <div className={css.container} style={{height}}><div className={css.fallback}><span aria-hidden="true">◇</span><span>No structure selected</span></div></div>

  return (
    <><div ref={shellRef} className={`${css.container} ${isFullscreen ? css.fullscreen : ''}`} style={isFullscreen ? undefined : { height }}>
      <div ref={containerRef} className={`${css.viewport} ${withViewerStyles ? css.helixOnlyControls : ''}`} />
      {withInspection && viewerState === 'ready' && !timelineBusy && <ViewerAtomLabels plugin={viewerRef.current?.plugin} labels={atomLabels} />}
      {!filePath && !data && !density && <div className={css.fallback}><span aria-hidden="true">◇</span><span>No structure selected</span></div>}
      {(loading || error) && <div className={css.fallback} role={error ? 'alert' : 'status'}>{loading ? <div className={css.spinner} /> : <span aria-hidden="true">!</span>}<span>{error || 'Loading 3D structure…'}</span></div>}
      {isFullscreen && <div className={css.fullscreenTitle}>{label || '3D Structure Viewer'}</div>}
      {showToolbar && !!(filePath || data || density) && !loading && !error && (
        <div className={css.toolbar}>
          {!!(filePath || data) && <button type="button" className={css.toolBtn} disabled={changingAppearance || timelineBusy} onClick={() => setShowReprMenu(value => !value)} title="Change representation" aria-label="Change representation" aria-expanded={showReprMenu && !timelineBusy}>◈</button>}
          <button type="button" disabled={timelineBusy} className={`${css.toolBtn} ${spinning ? css.toolBtnActive : ''}`} onClick={toggleSpin} title={spinning ? 'Stop rotation' : 'Rotate structure'} aria-label={spinning ? 'Stop rotation' : 'Rotate structure'}>↻</button>
          <button type="button" disabled={timelineBusy} className={css.toolBtn} onClick={resetCamera} title="Reset camera" aria-label="Reset camera">⌖</button>
          {allowFullscreen && <button type="button" disabled={timelineBusy} className={css.toolBtn} onClick={() => void toggleFullscreen()} title={isFullscreen ? 'Exit full screen' : 'Full screen'} aria-label={isFullscreen ? 'Exit full screen' : 'Full screen'}>{isFullscreen ? '×' : '⛶'}</button>}
          {showReprMenu && !timelineBusy && <div className={css.reprDropdown}>{(['cartoon', 'ball-and-stick', 'spacefill', 'surface', ...(withScenes ? ['atoms'] : [])] as RepresentationType[]).map(type => <button type="button" key={type} aria-pressed={repr === type} className={`${css.reprOption} ${repr === type ? css.reprOptionActive : ''}`} onClick={() => void changeRepresentation(type)}>{type === 'ball-and-stick' ? 'Ball and stick' : type[0].toUpperCase() + type.slice(1)}</button>)}</div>}
        </div>
      )}
      {label && !isFullscreen && <span className={css.label}>{label}</span>}
    </div>{scenes}{maps}{display}{compare}{sequence}{inspection}{coordinates}{figures}{copyEditor}</>
  )
}
