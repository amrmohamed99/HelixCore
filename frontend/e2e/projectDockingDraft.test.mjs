import assert from 'node:assert/strict'
import test from 'node:test'
import { annealingOptions, emptyDockingDraft, loadProfileDockingDraft, readDockingDraft,
  saveProfileDockingDraft, writeDockingDraft } from '../src/lib/projectDockingDraft.ts'

const prefix = 'helix:project-docking-draft:v1:'
const receptor = `files/${'a'.repeat(32)}.pdbqt`
const ligand = `files/${'b'.repeat(32)}.pdbqt`

test('annealing draft preserves a partial geometric setup and submits only active options', t => {
  install(t)
  const draft = emptyDockingDraft()
  draft.scoring = 'autodock4'
  draft.search = 'annealing'
  Object.assign(draft.annealing, { schedule: 'geometric', cooling_factor: '', state_selection: 'last', cycles: '8' })
  assert(writeDockingDraft('first', draft))
  const reopened = readDockingDraft('first').draft
  assert.deepEqual(reopened, draft)
  assert.equal(annealingOptions(reopened.annealing), null)
  assert.deepEqual(annealingOptions({ ...reopened.annealing, cooling_factor: '.9' }), {
    cycles: 8, accepted_steps: 1000, rejected_steps: 1000, initial_rt_cal_per_mol: 100,
    schedule: 'geometric', cooling_factor: .9, state_selection: 'last',
  })
  assert(!('cooling_factor' in annealingOptions({ ...reopened.annealing, schedule: 'linear' })))
  assert.equal(annealingOptions({ ...reopened.annealing, schedule: 'linear', cycles: '8.5' }), null)
})

test('optional annealing move and initialization inputs reopen and validate independently', t => {
  const store = install(t)
  store.set(prefix + 'old', JSON.stringify({ version: 1, search: 'annealing', annealing: { cycles: '8' } }))
  const old = readDockingDraft('old').draft
  assert(!('moves' in annealingOptions(old.annealing)))
  assert(!('initialization' in annealingOptions(old.annealing)))
  const draft = emptyDockingDraft()
  Object.assign(draft.annealing, { translation_angstrom: '0.5', rotation_degrees: '12', torsion_degrees: '18',
    translation_factor: '.85', rotation_factor: '.9', torsion_factor: '.75',
    customizeInitialization: true, max_initial_energy_kcal_mol: '0', max_attempts: '3' })
  assert(writeDockingDraft('custom', draft))
  const reopened = readDockingDraft('custom').draft
  assert.deepEqual(reopened, draft)
  assert.deepEqual(annealingOptions(reopened.annealing).moves, { translation_angstrom: .5, rotation_degrees: 12,
    torsion_degrees: 18, translation_factor: .85, rotation_factor: .9, torsion_factor: .75 })
  assert.deepEqual(annealingOptions(reopened.annealing).initialization, { max_initial_energy_kcal_mol: 0, max_attempts: 3 })
  assert.equal(annealingOptions({ ...reopened.annealing, max_attempts: '1.5' }), null)
  assert.equal(annealingOptions({ ...reopened.annealing, max_initial_energy_kcal_mol: '' }), null)
  assert.equal(annealingOptions({ ...reopened.annealing, rotation_factor: '1.01' }), null)
  assert(!('initialization' in annealingOptions({ ...reopened.annealing, customizeInitialization: false, max_attempts: '' })))
})

function install(t, store = new Map()) {
  const previous = Object.getOwnPropertyDescriptor(globalThis, 'localStorage')
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: {
    getItem: key => store.get(key) ?? null,
    setItem: (key, value) => store.set(key, value),
    removeItem: key => store.delete(key),
  } })
  t.after(() => previous ? Object.defineProperty(globalThis, 'localStorage', previous) : delete globalThis.localStorage)
  return store
}

test('electron draft storage keeps partial grids and advanced settings separate by project', t => {
  install(t)
  const draft = emptyDockingDraft()
  draft.receptors[receptor] = ['1.5', '2', '', '20', '20', '20']
  draft.placements[receptor] = 'residue'
  draft.ligands = [ligand]
  draft.scoring = 'autodock4'
  draft.search = 'ga'
  draft.settings.evaluations = '1250'
  assert(writeDockingDraft('first', draft))
  assert.deepEqual(readDockingDraft('first'), { draft, restored: true, error: false })
  assert.deepEqual(readDockingDraft('second'), { draft: emptyDockingDraft(), restored: false, error: false })
  assert(writeDockingDraft('first', null))
  assert.equal(readDockingDraft('first').restored, false)
})

test('local draft ignores invalid references and unsupported values; bad versions fail closed', t => {
  const store = install(t)
  store.set(prefix + 'first', JSON.stringify({ version: 1, scoring: 'unknown', search: 'unknown',
    receptors: { '../source.pdbqt': [1, 2, 3, 4, 5, 6], [receptor]: ['1', 'NaN', '', '4', '5', '6'] },
    placements: { [receptor]: 'residue' }, ligands: [ligand, ligand, 'C:/absolute.pdbqt'],
    settings: { exhaustiveness: '12', seed: 'Infinity' } }))
  const expected = emptyDockingDraft()
  expected.ligands = [ligand]
  expected.settings.exhaustiveness = '12'
  assert.deepEqual(readDockingDraft('first'), { draft: expected, restored: true, error: false })
  for (const invalid of ['{', '{"version":2}', 'x'.repeat(2 * 1024 * 1024 + 1)]) {
    store.set(prefix + 'first', invalid)
    assert.deepEqual(readDockingDraft('first'), { draft: emptyDockingDraft(), restored: false, error: true })
  }
})

test('unavailable storage is reported and an oversized write leaves the previous draft intact', t => {
  const store = install(t)
  const draft = emptyDockingDraft()
  draft.ligands = [ligand]
  assert(writeDockingDraft('first', draft))
  const before = store.get(prefix + 'first')
  const oversized = { ...draft, ligands: Array(70000).fill(ligand) }
  assert.equal(writeDockingDraft('first', oversized), false)
  assert.equal(store.get(prefix + 'first'), before)
  for (const name of ['setItem', 'getItem', 'removeItem']) {
    globalThis.localStorage[name] = () => { throw new Error('storage unavailable') }
  }
  assert.equal(writeDockingDraft('first', draft), false)
  assert.equal(writeDockingDraft('first', null), false)
  assert.equal(readDockingDraft('first').error, true)
})

test('legacy draft migrates once; a cleared profile record overrides a stale rollback mirror', async t => {
  const store = install(t)
  const records = new Map()
  const calls = []
  Object.defineProperty(globalThis, 'window', { configurable: true, value: { electronAPI: {
    readDockingDraft: async id => records.get(id),
    writeDockingDraft: async (id, raw) => { calls.push(raw); records.set(id, raw) },
  } } })
  t.after(() => { delete globalThis.window })
  const draft = emptyDockingDraft()
  draft.settings.exhaustiveness = '15'
  assert(writeDockingDraft('first', draft))
  const mirror = store.get(prefix + 'first')
  assert.deepEqual(await loadProfileDockingDraft('first'), { draft, restored: true, error: false })
  assert.equal(calls.length, 1)
  await loadProfileDockingDraft('first')
  assert.equal(calls.length, 1)
  assert(await saveProfileDockingDraft('first', null))
  assert.equal(store.has(prefix + 'first'), false)
  store.set(prefix + 'first', mirror)
  assert.equal((await loadProfileDockingDraft('first')).restored, false)
  assert.equal(calls.length, 2)
})
