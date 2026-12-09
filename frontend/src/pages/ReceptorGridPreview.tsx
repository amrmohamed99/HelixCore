import { lazy, Suspense, useEffect, useMemo, useRef, useState } from 'react'
import { Alert } from '@/components/shared'
import { readStructure, structureVersion } from '@/lib/portableProjects'
import type { Placement, Vector } from '@/lib/portableProjects'
import { autoGridCenterFits, autoGridIntervals, expandAutoGridEdges, projectGridGeometry } from '@/lib/projectGridGeometry'
import s from '@/styles/shared.module.css'
import p from './ProjectRun.module.css'

type Atom = { coords: Vector; residue: string }
const ProjectGridCanvas = lazy(() => import('./ProjectGridCanvas'))

function parseAtoms(text: string): Atom[] {
  const atoms: Atom[] = []
  for (const line of text.split(/\r?\n/)) {
    if (!line.startsWith('ATOM  ') && !line.startsWith('HETATM')) continue
    const fields = [line.slice(30, 38), line.slice(38, 46), line.slice(46, 54)]
    const coords = fields.map(Number) as Vector
    if (fields.every((field) => field.trim()) && coords.every(Number.isFinite)) {
      const name = line.slice(17, 20).trim()
      const chain = line.slice(21, 22).trim() || 'unlabelled'
      atoms.push({ coords, residue: `${name} ${line.slice(22, 27).trim()} · chain ${chain}` })
    }
  }
  return atoms
}

function bounds(atoms: Atom[]): [Vector, Vector] {
  const min: Vector = [Infinity, Infinity, Infinity]
  const max: Vector = [-Infinity, -Infinity, -Infinity]
  for (const atom of atoms) atom.coords.forEach((value, index) => {
    min[index] = Math.min(min[index], value)
    max[index] = Math.max(max[index], value)
  })
  return [min, max]
}

export default function ReceptorGridPreview({ project, path, values, mapSpacing, onApply }: {
  project: string; path: string; values: string[]; mapSpacing?: number | null; onApply: (values: string[], placement: Placement) => void
}) {
  const [open, setOpen] = useState(false)
  const [view, setView] = useState<{ atoms: Atom[]; source?: string; error?: string } | null>(null)
  const [mode, setMode] = useState('orthogonal')
  const [residue, setResidue] = useState('')
  const [alpha, setAlpha] = useState('0.12')
  const [color, setColor] = useState('accent')
  const [visible, setVisible] = useState(true)
  const [placementError, setPlacementError] = useState('')
  const mapHint = useRef<HTMLParagraphElement>(null)
  useEffect(() => {
    if (!open || view) return
    const fetch = new AbortController()
    readStructure(project, structureVersion(path), fetch.signal).then((text) => {
      const atoms = parseAtoms(text)
      if (!fetch.signal.aborted) setView({ atoms, source: text, error: atoms.length ? undefined : 'No valid atom coordinates found' })
    }).catch((error: Error) => {
      if (!fetch.signal.aborted) setView({ atoms: [], error: error.message })
    })
    return () => fetch.abort()
  }, [open, path, project, view])
  const residues = useMemo(() => [...new Set(view?.atoms.map((atom) => atom.residue) ?? [])], [view])
  const span = useMemo(() => view?.atoms.length ? bounds(view.atoms) : null, [view])
  const placement = (which: Placement) => {
    if (!view?.atoms.length) return
    const atoms = which === 'residue' ? view.atoms.filter((atom) => atom.residue === residue) : view.atoms
    if (!atoms.length) return
    const [lo, hi] = bounds(atoms)
    const center = lo.map((x, i) => ((x + hi[i]) / 2).toFixed(3))
    const edges = lo.map((x, i) => Math.max(which === 'residue' ? 20 : 1, hi[i] - x + 8)) as Vector
    if (mapSpacing !== undefined) {
      if (mapSpacing === null) return
      if (!autoGridCenterFits(center.map(Number) as Vector)) {
        setPlacementError('The preset center falls outside AutoGrid’s coordinate limits.')
        return
      }
      // Account for rounding the center before fitting; keep 4 Å of padding on both faces.
      const enclosingEdges = edges.map((edge, i) => Math.max(edge,
        2 * (Math.max(Number(center[i]) - lo[i], hi[i] - Number(center[i])) + 4))) as Vector
      const mappedEdges = expandAutoGridEdges(enclosingEdges, mapSpacing)
      if (!mappedEdges) {
        setPlacementError('This preset exceeds 126 AutoGrid intervals at the selected spacing. Increase the spacing or select a smaller region.')
        return
      }
      setPlacementError('')
      onApply([...center, ...mappedEdges], which)
      return
    }
    if (edges.some((edge) => edge > 126)) {
      setPlacementError('This box exceeds Vina’s maximum size. Choose a residue or enter a smaller manual box.')
      return
    }
    setPlacementError('')
    onApply([...center, ...edges.map((edge) => edge.toFixed(3))], which)
  }
  const geometry = useMemo(() => projectGridGeometry(values), [values])
  const drawn = visible ? geometry : null
  const expanded = geometry && typeof mapSpacing === 'number' && autoGridCenterFits(geometry.center) && !autoGridIntervals(geometry, mapSpacing)
    ? expandAutoGridEdges(geometry.size, mapSpacing) : null
  return <details onToggle={(event) => setOpen(event.currentTarget.open)}>
    <summary className={p.summary}>Preview and place grid</summary>
    {open && <div className={p.section}>
      {!view && <p className={p.muted} role="status">Loading receptor coordinates…</p>}
      {(view?.error || placementError) && <Alert message={view?.error || placementError} />}
      {view?.error && <div className={p.actions}><button type="button" className={s.btnSecondary} onClick={() => setView(null)}>Retry Preview</button></div>}
      {view && span && <>
        <div className={p.actions}>
          <button type="button" className={s.btnSecondary} disabled={mapSpacing === null} onClick={() => placement('whole_receptor')}>Fit Whole Receptor</button>
          <label className={p.axis}><span className={s.label}>Center on residue</span>
            <select className={s.input} value={residue} onChange={(event) => setResidue(event.target.value)}>
              <option value="">Choose a residue</option>{residues.map((value) => <option key={value}>{value}</option>)}
            </select>
          </label>
          <button type="button" className={s.btnSecondary} disabled={!residue || mapSpacing === null} onClick={() => placement('residue')}>Apply Residue Box</button>
          {expanded && <button type="button" className={s.btnSecondary} onClick={() => {
            onApply([...values.slice(0, 3), ...expanded], 'manual')
            setPlacementError('')
            mapHint.current?.focus()
          }}>Expand Edges to AutoGrid Spacing</button>}
          <button type="button" className={s.btnSecondary} disabled={!values.some(Boolean)} onClick={() => {
            onApply(Array(6).fill(''), 'manual')
            setPlacementError('')
          }}>Clear Grid</button>
        </div>
        {mapSpacing !== undefined && <p ref={mapHint} tabIndex={-1} className={p.muted}>Presets expand edges outward to fit AutoGrid. Changing the spacing never rewrites a box.</p>}
        <div className={p.actions}>
          <label className={p.axis}><span className={s.label}>Preview mode</span>
            <select className={s.input} value={mode} onChange={(event) => setMode(event.target.value)}>
              <option value="orthogonal">Orthogonal (XY, XZ, YZ)</option><option value="3d">Interactive 3D</option>
            </select>
          </label>
          <label className={p.option}><input type="checkbox" checked={visible} onChange={event => setVisible(event.target.checked)} /> Show docking box</label>
          <label className={p.axis}><span className={s.label}>Box color</span>
            <select className={s.input} value={color} onChange={(event) => setColor(event.target.value)}>
              <option value="accent">Blue</option><option value="green">Green</option><option value="rose">Rose</option>
            </select>
          </label>
          <label className={p.axis}><span className={s.label}>Box fill opacity</span>
            <input type="range" min="0" max=".45" step=".01" value={alpha} onChange={(event) => setAlpha(event.target.value)} />
          </label>
        </div>
        {!geometry && <p className={p.muted}>No box to preview. Enter a center and three positive edge lengths, or use a placement preset.</p>}
        {mode === '3d' && view.source ? <Suspense fallback={<p className={p.muted} role="status">Loading the interactive 3D preview…</p>}>
          <ProjectGridCanvas source={view.source} geometry={drawn} color={color} opacity={Number(alpha)} />
        </Suspense> : <div className={p.projections}>
          {([[0, 1, 'XY'], [0, 2, 'XZ'], [1, 2, 'YZ']] as const).map(([x, y, title]) => {
            const lo = [x, y].map((axis) => drawn ? Math.min(span[0][axis], drawn.min[axis]) : span[0][axis])
            const hi = [x, y].map((axis) => drawn ? Math.max(span[1][axis], drawn.max[axis]) : span[1][axis])
            const scale = Math.min(200 / Math.max(1, hi[0] - lo[0]), 114 / Math.max(1, hi[1] - lo[1]))
            const h = (value: number) => 14 + (value - lo[0]) * scale
            const v = (value: number) => 128 - (value - lo[1]) * scale
            const stride = Math.max(1, Math.ceil(view.atoms.length / 1500))
            const points = view.atoms.filter((_, i) => i % stride === 0)
            return <svg key={title} className={p.projection} viewBox="0 0 228 151" role="img" aria-label={`${title} receptor and grid projection in angstroms`}>
              {points.map(({coords}, i) => <circle key={i} cx={h(coords[x])} cy={v(coords[y])} r="1" fill="var(--text-secondary)" />)}
              {drawn && <rect x={h(drawn.min[x])} y={v(drawn.max[y])} width={drawn.size[x] * scale} height={drawn.size[y] * scale}
                fill={`var(--${color})`} fillOpacity={Number(alpha)} stroke={`var(--${color})`} strokeWidth="1.6" />}
              <text x="14" y="144" fill="var(--text-secondary)" fontSize="10">{title} · Å</text>
            </svg>
          })}
        </div>}
        <p className={p.muted}>The box uses the receptor’s coordinates and physical edge lengths (Å). Camera and display controls do not change the run settings.</p>
      </>}
    </div>}
  </details>
}
