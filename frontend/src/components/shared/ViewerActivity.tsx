import { useId, useState } from 'react'
import s from '@/styles/shared.module.css'
import css from './StructureViewer.module.css'

export type ViewerNotice = {
  level: 'info' | 'success' | 'warning' | 'error'
  area: 'Source' | 'Canvas' | 'Density map'
  message: string
}
export type ViewerActivityEntry = ViewerNotice & { id: number; time: string }
const limitOptions = [3, 5, 10, 25]
const labels = {info:'Info',success:'Ready',warning:'Warning',error:'Error'} as const

export default function ViewerActivity({ entries, onClear, pending, className }: {
  entries: readonly ViewerActivityEntry[]; onClear: () => void; pending: boolean; className?: string
}) {
  const id=useId()
  const [filter,setFilter]=useState('all')
  const [limit,setLimit]=useState(5)
  const rows=(filter==='issues'?entries.filter(row=>row.level==='warning'||row.level==='error'):entries).slice(0,limit)
  const summary=entries.length ? `Viewer activity · ${entries.length}` : 'Viewer activity'
  return <details className={`${css.scenes}${className ? ' '+className : ''}`}>
    <summary>{summary}</summary>
    <section className={css.sceneBody} aria-label="Viewer activity">
      <p>Review source checks, canvas loading and density-map messages from this visit. The latest 25 entries stay here until you clear them or leave the Viewer.</p>
      {pending && <p role="status">Checking structure source…</p>}
      {entries.length>0 && <div className={css.sceneFields}>
        <div className={s.formGroup}>
          <label className={s.label} htmlFor={id+'-filter'}>Messages</label>
          <select id={id+'-filter'} className={s.select} value={filter} onChange={event=>setFilter(event.target.value)}>
            <option value="all">All activity</option><option value="issues">Warnings and errors</option>
          </select>
        </div>
        <div className={s.formGroup}>
          <label className={s.label} htmlFor={id+'-count'}>Show latest</label>
          <select id={id+'-count'} className={s.select} value={limit} onChange={event=>setLimit(Number(event.target.value))}>
            {limitOptions.map(value=><option key={value} value={value}>{value}</option>)}
          </select>
        </div>
      </div>}
      {rows.length ? <ol className={css.activityList} aria-label="Recent messages">
        {rows.map(row=><li className={css.activityItem} key={row.id}>
          <div className={css.activityMeta}>
            <span className={css.activityLabel} data-level={row.level}>{labels[row.level]}</span>
            <span>{row.area}</span>
            <time dateTime={row.time}>{new Date(row.time).toLocaleTimeString([], { hour:'2-digit',minute:'2-digit',second:'2-digit' })}</time>
          </div>
          <p>{row.message}</p>
        </li>)}
      </ol> : <p role="status">{entries.length?'No warnings or errors in this visit.':'No activity yet.'}</p>}
      {entries.length>0 && <div className={css.sceneActions}>
        <button type="button" className={s.btnSecondary} onClick={event=>{
          event.currentTarget.closest('details')?.querySelector('summary')?.focus()
          onClear()
        }}>Clear activity</button>
      </div>}
    </section>
  </details>
}
