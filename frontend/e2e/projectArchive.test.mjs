import assert from 'node:assert/strict'
import { mkdtemp, readFile, readdir, rm, writeFile } from 'node:fs/promises'
import { createServer } from 'node:http'
import { tmpdir } from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { saveProjectArchive } from '../electron/projectArchive.ts'

test('archive streaming publishes completed output and preserves an existing destination on interruption', async () => {
  const folder = await mkdtemp(path.join(tmpdir(), 'helix-archive-test-'))
  const destination = path.join(folder, 'selected.zip')
  const bytes = Buffer.from('archive transfer fixture')
  const server = createServer((request, response) => {
    if (request.url === '/busy') {
      response.writeHead(409).end()
      return
    }
    response.writeHead(200, { 'Content-Type': 'application/zip', 'Content-Length': bytes.length })
    if (request.url === '/broken') {
      response.write(bytes.subarray(0, 4), () => response.destroy())
    } else {
      response.end(bytes)
    }
  })
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
  const origin = 'http://127.0.0.1:' + server.address().port
  try {
    await writeFile(destination, 'existing archive')
    await assert.rejects(saveProjectArchive(origin + '/busy', destination, AbortSignal.timeout(3000)), /active run/)
    await assert.rejects(saveProjectArchive(origin + '/broken', destination, AbortSignal.timeout(3000)))
    assert.equal(await readFile(destination, 'utf8'), 'existing archive')
    assert.deepEqual(await readdir(folder), ['selected.zip'])
    await saveProjectArchive(origin + '/complete', destination, AbortSignal.timeout(3000))
    assert.deepEqual(await readFile(destination), bytes)
    assert.deepEqual(await readdir(folder), ['selected.zip'])
  } finally {
    server.closeAllConnections()
    await new Promise(resolve => server.close(resolve))
    await rm(folder, { recursive: true, force: true })
  }
})
