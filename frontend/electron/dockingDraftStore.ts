import { randomUUID } from 'node:crypto'
import { mkdir, open, rename, unlink } from 'node:fs/promises'
import { join } from 'node:path'

const LIMIT = 2 * 1024 * 1024
const validId = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/

// undefined: no record to migrate from this store; null: deliberately cleared.
export function createDockingDraftStore(profile: string) {
  const root = join(profile, 'docking-drafts')
  const pending = new Map<string, Promise<unknown>>()
  function access<T>(id: unknown, run: (file: string) => Promise<T>): Promise<T> {
    if (typeof id !== 'string' || !validId.test(id)) return Promise.reject(new Error('Invalid project ID'))
    const task = (pending.get(id) ?? Promise.resolve()).catch(() => {}).then(() => run(join(root, id + '.json')))
    pending.set(id, task)
    const release = () => { if (pending.get(id) === task) pending.delete(id) }
    void task.then(release, release)
    return task
  }
  return {
    read: (id: unknown) => access(id, async file => {
      const handle = await open(file, 'r').catch((error: NodeJS.ErrnoException) => {
        if (error.code !== 'ENOENT') throw error
      })
      if (!handle) return undefined
      try {
        // Bound the read itself, not just the reported size.
        const buffer = Buffer.alloc(LIMIT + 1)
        let count = 0
        while (count < buffer.length) {
          const { bytesRead } = await handle.read(buffer, count, buffer.length - count, null)
          if (!bytesRead) break
          count += bytesRead
        }
        if (count > LIMIT) throw new Error('Draft size limit')
        const raw = buffer.toString('utf8', 0, count)
        return raw === 'null' ? null : raw
      } finally { await handle.close() }
    }),
    write: (id: unknown, raw: unknown) => access(id, async file => {
      if (raw !== null && (typeof raw !== 'string' || Buffer.byteLength(raw) > LIMIT || JSON.parse(raw)?.version !== 1)) {
        throw new Error('Invalid draft record')
      }
      await mkdir(root, { recursive: true, mode: 0o700 })
      const temporary = file + '.' + randomUUID() + '.tmp'
      const handle = await open(temporary, 'wx', 0o600)
      try {
        try {
          await handle.writeFile(raw === null ? 'null' : raw, 'utf8')
          await handle.sync()
        } finally { await handle.close() }
        await rename(temporary, file)
      } finally {
        await unlink(temporary).catch(() => {})
      }
    }),
  }
}
