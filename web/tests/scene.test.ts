import { test } from 'node:test'
import assert from 'node:assert/strict'
import { toWorld } from '../src/topics.ts'

test('局部坐标东、北、高转换至 Three.js', () => {
  assert.deepEqual(toWorld([2, 9, -3]).toArray(), [2, -3, -9])
  assert.deepEqual(toWorld([-2, -9, 3]).toArray(), [-2, 3, 9])
})
