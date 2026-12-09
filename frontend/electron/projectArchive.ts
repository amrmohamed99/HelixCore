import { createWriteStream } from 'node:fs'
import { mkdtemp, rename, unlink, rmdir } from 'node:fs/promises'
import path from 'node:path'
import { Readable } from 'node:stream'
import { pipeline } from 'node:stream/promises'
import type { ReadableStream } from 'node:stream/web'

export async function saveProjectArchive(url: string, destination: string, signal: AbortSignal) {
  const response = await fetch(url, { redirect: 'error', signal })
  if (!response.ok) {
    if (response.status === 409) {
      await response.body?.cancel()
      throw new Error('Wait for the active run to finish or recover the interrupted run before exporting.')
    }
    await response.body?.cancel()
    throw new Error(`Could not prepare the project archive (HTTP ${response.status}).`)
  }
  if (!response.body || response.headers.get('content-type')?.split(';')[0] !== 'application/zip') {
    await response.body?.cancel()
    throw new Error('Helix did not receive a project archive.')
  }
  const scratch = await mkdtemp(path.join(path.dirname(destination), '.helix-export-')).catch(async error => {
    await response.body?.cancel()
    throw error
  })
  const pending = path.join(scratch, 'archive.part')
  try {
    await pipeline(Readable.fromWeb(response.body as unknown as ReadableStream),
      createWriteStream(pending, { flags: 'wx', mode: 0o600 }), { signal })
    signal.throwIfAborted()
    await rename(pending, destination)
  } finally {
    await unlink(pending).catch(() => {})
    await rmdir(scratch).catch(() => {})
  }
}
