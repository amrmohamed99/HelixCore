import type { Camera } from 'molstar/lib/mol-canvas3d/camera'
import { Vec3 } from 'molstar/lib/mol-math/linear-algebra/3d/vec3'
import type { ViewerSceneSnapshot } from './StructureViewer'

export const motionLabels = {
  orbit: 'Horizontal orbit', rock: 'Tilt rock', roll: 'Camera roll', nutation: 'Circular tilt',
  scenes: 'Scene sequence', sceneSweep: 'Scene sweep',
  models: 'Model sequence', modelSweep: 'Model sweep',
} as const
export type Motion = keyof typeof motionLabels
export type SavedView = { id: number; name: string; snapshot: ViewerSceneSnapshot }
export type Program = { id: number; motion: Motion; frames: number; angle: number; base: ViewerSceneSnapshot }
export type TimelineFrame = { snapshot: ViewerSceneSnapshot; label: string; model?: number }
export const MAX_TIMELINE_FRAMES = 240
export const isSceneMotion = (motion: Motion) => motion === 'scenes' || motion === 'sceneSweep'
export const isModelMotion = (motion: Motion) => motion === 'models' || motion === 'modelSweep'
export const programLength = (p: Program, scenes: SavedView[], models: number) =>
  isSceneMotion(p.motion) ? scenes.length * (p.motion === 'sceneSweep' ? 2 : 1) :
  isModelMotion(p.motion) ? models * (p.motion === 'modelSweep' ? 2 : 1) : p.frames

type Vector = Camera.Snapshot['position']
const cross = (a: Vector, b: Vector): Vector => Vec3.cross(Vec3(), a, b)
const unit = (a: Vector): Vector => {
  const length = Math.hypot(...a) || 1
  return Vec3.create(a[0]/length, a[1]/length, a[2]/length)
}
function rotate(v: Vector, axis: Vector, angle: number): Vector {
  const c = Math.cos(angle), s = Math.sin(angle), perpendicular = cross(axis, v)
  const parallel = (axis[0]*v[0] + axis[1]*v[1] + axis[2]*v[2]) * (1-c)
  return Vec3.create(v[0]*c+perpendicular[0]*s+axis[0]*parallel, v[1]*c+perpendicular[1]*s+axis[1]*parallel, v[2]*c+perpendicular[2]*s+axis[2]*parallel)
}

function cameraAt(camera: Camera.Snapshot, motion: Motion, angle: number, index: number, length: number): Camera.Snapshot {
  if (index === 0) return camera
  const { position, target } = camera
  const offset = Vec3.sub(Vec3(), position, target)
  const axis = unit(offset), right = unit(cross(camera.up, axis)), up = cross(axis, right)
  const phase = 2 * Math.PI * index / length, extent = angle * Math.PI / 180
  if (motion === 'roll') return { ...camera, up: rotate(camera.up, axis, extent * index / length) }
  const tiltAxis = motion === 'rock' ? right : motion === 'nutation' ?
    unit(Vec3.create(right[0]*Math.cos(phase)+up[0]*Math.sin(phase), right[1]*Math.cos(phase)+up[1]*Math.sin(phase), right[2]*Math.cos(phase)+up[2]*Math.sin(phase))) : up
  const turn = motion === 'rock' ? extent * Math.sin(phase) : motion === 'nutation' ? extent * Math.sin(phase/2) : extent * index / length
  const result = rotate(offset, tiltAxis, turn)
  return { ...camera, position: Vec3.add(Vec3(), result, target), up: rotate(camera.up, tiltAxis, turn) }
}

function traversal(count: number, sweep: boolean) {
  const forward = Array.from({ length: count }, (_, index) => index)
  return sweep ? [...forward, ...forward.slice().reverse()] : forward
}

export function makeTimeline(programs: Program[], scenes: SavedView[], modelCount: number): TimelineFrame[] {
  return programs.flatMap<TimelineFrame>(({ motion, base, frames, angle }) => {
    if (isSceneMotion(motion)) return traversal(scenes.length, motion === 'sceneSweep').map(index => ({
      snapshot: scenes[index].snapshot, label: scenes[index].name, model: scenes[index].snapshot.modelIndex,
    }))
    if (isModelMotion(motion)) return traversal(modelCount, motion === 'modelSweep').map(index => ({
      snapshot: base, label: `Model ${index+1}`, model: index,
    }))
    return Array.from({ length: frames }, (_, index) => ({
      snapshot: { ...base, camera: cameraAt(base.camera, motion, angle, index, frames) },
      label: motionLabels[motion], model: base.modelIndex,
    }))
  })
}
