import { useEffect, useState } from 'react'
import { readRun } from '@/lib/portableProjects'
import type { RunSummary } from '@/lib/portableProjects'

export function useProjectRun(project: string, run: string, revision: number) {
  const [result, setResult] = useState<{ key: string; data?: RunSummary; error?: string } | null>(null)
  const key = `${project}/${run}`
  useEffect(() => {
    if (!project || !run) return
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    const load = async () => {
      try {
        const data = await readRun(project, run, controller.signal)
        if (controller.signal.aborted) return
        setResult({ key, data })
        if (data.active) timer = setTimeout(load, 750)
      } catch (error) {
        if (!controller.signal.aborted) {
          setResult((old) => ({
            key, data: old?.key === key ? old.data : undefined,
            error: error instanceof Error ? error.message : 'Could not load the run',
          }))
        }
      }
    }
    void load()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [key, project, run, revision])
  return result?.key === key ? result : null
}
