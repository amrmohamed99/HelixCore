import type { Vector } from './portableProjects'

export type ProjectGridGeometry = {
  center: Vector
  size: Vector
  min: Vector
  max: Vector
}

export function projectGridGeometry(values: readonly string[]): ProjectGridGeometry | null {
  if (values.length !== 6 || values.some(value => !value.trim())) return null
  const numbers = values.map(Number)
  const center = numbers.slice(0, 3) as Vector
  const size = numbers.slice(3) as Vector
  if (!numbers.every(Number.isFinite) || size.some(edge => edge <= 0)) return null
  const min = center.map((value, i) => value - size[i] / 2) as Vector
  const max = center.map((value, i) => value + size[i] / 2) as Vector
  if (![...min, ...max].every(Number.isFinite) || min.some((value, i) => value >= max[i])) return null
  return { center, size, min, max }
}

const isThousandth = (value: number) => Number.isFinite(value) && value === Number(value.toFixed(3))

export function autoGridSpacing(text: string): number | null {
  const value = Number(text)
  return value >= .1 && value <= 1 && isThousandth(value) ? value : null
}

export const autoGridCenterFits = (center: Vector) => center.every(value => Math.abs(value) <= 9999 && isThousandth(value))

export function autoGridIntervals(geometry: ProjectGridGeometry | null, spacing: number | null): Vector | null {
  if (!geometry || spacing === null || !autoGridCenterFits(geometry.center)) return null
  const steps = geometry.size.map(edge => {
    if (edge > 126 || !isThousandth(edge)) return 0
    return Math.round(edge * 1000) / Math.round(spacing * 1000)
  }) as Vector
  return steps.every(step => step >= 2 && step <= 126 && step % 2 === 0) ? steps : null
}

// Presets and explicit expansion round outward only. Manual values are never rewritten on spacing changes.
export function expandAutoGridEdges(edges: Vector, spacing: number): string[] | null {
  if (autoGridSpacing(String(spacing)) === null || edges.some(edge => !Number.isFinite(edge) || edge <= 0)) return null
  const stepInThousandths = Math.round(spacing * 1000) * 2
  const supportedEdges = Array.from({ length: 63 }, (_, i) => (i + 1) * stepInThousandths / 1000)
  const expanded = edges.map(edge => supportedEdges.find(candidate => candidate >= edge))
  return expanded.every(edge => edge !== undefined) ? expanded.map(edge => edge.toFixed(3)) : null
}
