import assert from 'node:assert/strict'
import { mkdtemp, readdir, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'
import { createDockingDraftStore } from '../electron/dockingDraftStore.ts'

const id = '601c9cd4-3c99-437b-b8d3-ece3f51b394a'
const other = 'fca16b29-0b04-4567-9178-aa077580721c'
const record = (value) => JSON.stringify({ version: 1, settings: { exhaustiveness: value } })

async function profile(t) {
  const result = await mkdtemp(join(tmpdir(), 'helix-draft-test-'))
  t.after(() => rm(result, { recursive: true, force: true }))
  return result
}

test('serializes saves and discard and keeps a cleared record distinct from an absent record', async t => {
  const directory = await profile(t)
  const store = createDockingDraftStore(directory)
  assert.equal(await store.read(id), undefined)
  const first = store.write(id, record('12'))
  const second = store.write(id, record('24'))
  const read = store.read(id)
  const discard = store.write(id, null)
  await Promise.all([first, second, discard])
  assert.equal(await read, record('24'))
  const reopened = createDockingDraftStore(directory)
  assert.equal(await reopened.read(id), null)
  assert.equal(await reopened.read(other), undefined)
  assert.deepEqual(await readdir(join(directory, 'docking-drafts')), [id + '.json'])
})

test('bad version, oversized bytes and invalid project key cannot replace the prior record', async t => {
  const directory = await profile(t)
  const store = createDockingDraftStore(directory)
  await store.write(id, record('23'))
  await assert.rejects(store.write(id, '{"version":2}'))
  await assert.rejects(store.write(id, 'é'.repeat(1024 * 1024 + 1)))
  await assert.rejects(store.write('../settings', record('99')))
  assert.equal(await store.read(id), record('23'))
  const file = join(directory, 'docking-drafts', id + '.json')
  await writeFile(file, 'x'.repeat(2 * 1024 * 1024 + 1))
  await assert.rejects(store.read(id), /size limit/)
})
