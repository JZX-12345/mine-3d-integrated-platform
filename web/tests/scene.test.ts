import assert from 'node:assert/strict'
import test from 'node:test'
import {
  buildProfile,
  canonicalTargets,
  fileExtension,
  formatNumber,
  formatSigned,
  horizontalLength,
  niceStep,
  pointOnRouteAt,
  projectPointToRoute,
  resolveSceneId,
  safeFileUrl,
  verticalDelta,
  type MineRoute,
  type SceneData,
} from '../src/utils/scene.ts'

const route: MineRoute = {
  id: 'R1',
  name: '主巷',
  points: [
    [0, 0, 0],
    [3, 4, -2],
    [3, 8, -3],
  ],
}

test('中线纵剖面按水平投影累计里程并保留高程', () => {
  const profile = buildProfile(route)
  assert.deepEqual(
    profile.map((item) => [item.distance, item.z]),
    [
      [0, 0],
      [5, -2],
      [9, -3],
    ],
  )
  assert.equal(horizontalLength(route), 9)
  assert.equal(verticalDelta(route), -3)
})

test('剖面计算不修改输入且会跳过无效坐标', () => {
  const source = {
    points: [
      [0, 0, 0],
      [2, 0, -1],
      [Number.NaN, 2, 0],
      [2, 3, -2],
    ],
  } as unknown as MineRoute
  const before = JSON.stringify(source)
  const profile = buildProfile(source)
  assert.equal(profile.length, 3)
  assert.equal(profile[profile.length - 1]?.distance, 5)
  assert.equal(JSON.stringify(source), before)
})

test('测点投影返回最近点、沿线里程与切向', () => {
  const middle = projectPointToRoute(route, [3, 6, -2.5])
  assert.ok(middle)
  assert.ok(Math.abs(middle.x - 3) < 1e-10)
  assert.ok(Math.abs(middle.y - 6) < 1e-10)
  assert.ok(Math.abs(middle.along - 7) < 1e-10)
  assert.ok(middle.distance < 1e-10)
  assert.ok(Math.abs(middle.tangentX) < 1e-10)
  assert.ok(Math.abs(middle.tangentY - 1) < 1e-10)

  const first = projectPointToRoute(route, [1.5, 2])
  assert.ok(first)
  assert.ok(Math.abs(first.along - 2.5) < 1e-10)
  assert.ok(Math.abs(first.distance) < 1e-10)
})

test('按里程内插可还原中线三维点', () => {
  const at = pointOnRouteAt(route, 7)
  assert.ok(at)
  assert.equal(at.x, 3)
  assert.equal(at.y, 6)
  assert.ok(Math.abs(at.z + 2.5) < 1e-10)
  assert.equal(pointOnRouteAt(route, 0)?.x, 0)
  assert.equal(pointOnRouteAt({ points: [] }, 10), null)
})

test('入口别名与对象编号可规范为场景内的唯一编号', () => {
  const scene: SceneData = {
    demo: true,
    epoch: '2026-12-01',
    portal: [0, 0, 0],
    routes: [route],
    sections: [
      { id: 'S03', route: 'R1', s: 12, width: 4.2, height: 3.6, pos: [0, 0, 0] },
      { id: 'S04', route: 'R1', s: 20, width: 4, height: 3.4, pos: [0, 1, -1] },
    ],
    temps: [{ id: 'T01', name: '拱顶', temp: 33, abnormal: true, pos: [0, 1, 3] }],
  }
  assert.equal(resolveSceneId(scene, '井口'), 'portal')
  assert.equal(resolveSceneId(scene, 'portal'), 'portal')
  assert.equal(resolveSceneId(scene, 's03'), 'S03')
  assert.equal(resolveSceneId(scene, 'T01'), 'T01')
  assert.equal(resolveSceneId(scene, '未知编号'), '未知编号')
  assert.deepEqual(canonicalTargets(scene, ['S03', 's04', 'S03', 'portal', '井口', 'X99']), [
    'S03',
    'S04',
    'portal',
    'X99',
  ])
})

test('数字显示对缺测值给出占位符并保持符号语义', () => {
  assert.equal(formatNumber(4.2, 2), '4.20')
  assert.equal(formatNumber(undefined), '—')
  assert.equal(formatNumber(Number.NaN), '—')
  assert.equal(formatSigned(-1.25, 2), '-1.25')
  assert.equal(formatSigned(1.25, 2), '+1.25')
  assert.equal(formatSigned(0, 1), '0.0')
})

test('网格步长取易读的十进制增量', () => {
  assert.equal(niceStep(90, 7), 10)
  assert.equal(niceStep(280, 7), 50)
  assert.equal(niceStep(90, 4), 20)
  assert.equal(niceStep(0), 1)
})

test('文件链接仅放行站内相对地址、网络地址及安全协议', () => {
  assert.equal(fileExtension('净空分析报告.docx'), 'DOCX')
  assert.equal(fileExtension('位置图.pdf?download=1'), 'PDF')
  assert.equal(fileExtension('无扩展名'), '文件')
  assert.equal(safeFileUrl('/api/files/report.pdf'), '/api/files/report.pdf')
  assert.equal(safeFileUrl('https://example.test/map.pdf'), 'https://example.test/map.pdf')
  assert.equal(safeFileUrl('javascript:alert(1)'), '#')
  assert.equal(safeFileUrl('data:text/html,test'), '#')
})
