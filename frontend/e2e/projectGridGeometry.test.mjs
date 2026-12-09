import assert from 'node:assert/strict'
import test from 'node:test'
import { autoGridIntervals, autoGridSpacing, expandAutoGridEdges, projectGridGeometry } from '../src/lib/projectGridGeometry.ts'

test('projects keep signed centers and fractional physical edge lengths', () => {
  const values = ['-1.874', '13.215', '17.032', '18.125', '20.75', '22.5']
  const box = projectGridGeometry(values)
  assert.deepEqual(box.center, [-1.874, 13.215, 17.032])
  assert.deepEqual(box.size, [18.125, 20.75, 22.5])
  assert.deepEqual(box.min.map(value => +value.toFixed(6)), [-10.9365, 2.84, 5.782])
  assert.deepEqual(box.max.map(value => +value.toFixed(6)), [7.1885, 23.59, 28.282])
  assert.deepEqual(values, ['-1.874', '13.215', '17.032', '18.125', '20.75', '22.5'])
})

test('AutoGrid validation uses exact thousandths for spacing, centers and physical lengths', () => {
  const input = ['-1.874', '13.215', '17.032', '18', '18', '19.5']
  assert.deepEqual(autoGridIntervals(projectGridGeometry(input), autoGridSpacing('.375')), [48, 48, 52])
  assert.equal(autoGridIntervals(projectGridGeometry(input), autoGridSpacing('.4')), null)
  assert.equal(autoGridIntervals(projectGridGeometry([...input.slice(0, 5), '19.50000000001']), .375), null)
  assert.equal(autoGridIntervals(projectGridGeometry(['-1.8741', ...input.slice(1)]), .375), null)
  assert.equal(autoGridSpacing('.3750000000001'), null)
  assert.equal(autoGridSpacing('0.099'), null)
  assert.deepEqual(autoGridIntervals(projectGridGeometry(['0','0','0','0.2','0.4','12.6']), .1), [2,4,126])
  assert.equal(autoGridIntervals(projectGridGeometry(['0','0','0','0.2','0.4','12.8']), .1), null)
})

test('explicit AutoGrid expansion never shrinks the requested envelope or clips at the engine limit', () => {
  const requested = [17.6, 18.3, 19.21]
  const edges = expandAutoGridEdges(requested, .4)
  assert.deepEqual(edges, ['17.600', '18.400', '20.000'])
  assert.deepEqual(autoGridIntervals(projectGridGeometry(['0', '0', '0', ...edges]), .4), [44, 46, 50])
  assert.deepEqual(expandAutoGridEdges([.001, 50.4, .8], .4), ['0.800', '50.400', '0.800'])
  assert.equal(expandAutoGridEdges([50.40001, 1, 1], .4), null)
  assert.deepEqual(expandAutoGridEdges([8.034, 0.206, 12.978], .103), ['8.034', '0.206', '12.978'])
})

test('partial, non-finite and degenerate boxes have no drawable or submittable geometry', () => {
  const valid = ['0', '0', '0', '1', '1', '1']
  for (const invalid of [[], [...valid, '1'], ['', ...valid.slice(1)], ['NaN', ...valid.slice(1)],
    ['Infinity', ...valid.slice(1)], ['1e308', ...valid.slice(1)], [...valid.slice(0, 5), '0'],
    [...valid.slice(0, 5), '-20'], [...valid.slice(0, 5), '   ']]) {
    assert.equal(projectGridGeometry(invalid), null)
  }
})
