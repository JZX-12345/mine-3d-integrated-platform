import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import process from 'node:process'
import { chromium } from 'playwright-core'

const baseURL = (process.env.SMOKE_BASE_URL || 'http://127.0.0.1:5173').replace(/\/+$/, '')
const shotDir = path.resolve(process.env.SMOKE_SHOT_DIR || 'test-results')
const browserCandidates = [
  process.env.SMOKE_BROWSER,
  'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
  'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe',
  'C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe',
].filter(Boolean)
const executablePath = browserCandidates.find((candidate) => fs.existsSync(candidate))

if (!executablePath) {
  throw new Error('未找到可用于界面冒烟测试的浏览器，请设置 SMOKE_BROWSER。')
}

fs.mkdirSync(shotDir, { recursive: true })

const browser = await chromium.launch({
  executablePath,
  headless: true,
  args: [
    '--ignore-gpu-blocklist',
    '--enable-webgl',
    '--enable-unsafe-swiftshader',
    '--use-angle=swiftshader',
    '--disable-dev-shm-usage',
  ],
})

const context = await browser.newContext({
  viewport: { width: 1440, height: 900 },
  deviceScaleFactor: 1,
  locale: 'zh-CN',
  colorScheme: 'dark',
})
const page = await context.newPage()
page.setDefaultTimeout(15000)

const consoleErrors = []
const pageErrors = []
page.on('pageerror', error => pageErrors.push(error.message))
page.on('console', message => {
  if (message.type() === 'error') consoleErrors.push(message.text())
})
let connected = false
const topic = { id: 'check', name: '接口测试', unit: 'm', owner: '测试组' }
const requests = []
await page.route('**/api/**', route => {
  const req = route.request()
  const endpoint = new URL(req.url()).pathname
  if (endpoint === '/api/topics') return route.fulfill({ json: connected ? [topic] : [] })
  if (endpoint === '/api/topics/check') return route.fulfill({ json: {
    revision: 'a', data: { topic_id: 'check', demo: true, epoch: '2026-01-01',
      source: '测试', algorithm: 'test-v1', unit: 'm',
      points: [{ id: 'A', pos: [0, 0, 1], value: 4, abnormal: null }] },
  } })
  requests.push(req.postDataJSON())
  if (endpoint === '/api/query') return route.fulfill({ json: { mode: '本地查询', answer: 'A · 4 m' } })
  if (endpoint === '/api/exports') return route.fulfill({ json: { files: [{ name: 'test.pdf', url: '/api/files/test.pdf' }] } })
  return route.abort()
})
try {
  await page.goto(baseURL)
  await page.getByText(/暂无专题接入/).waitFor()
  await page.locator('[data-mine-label="portal"]').waitFor({ state: 'attached' })
  assert.equal(await page.getByText('发送').isDisabled(), true)
  for (const [width, height] of [[1366, 768], [1440, 900], [1920, 1080]]) {
    await page.setViewportSize({ width, height })
    await page.waitForTimeout(600)
    assert.ok(await page.locator('canvas').isVisible())
    assert.ok(await page.evaluate(() => document.body.scrollWidth <= innerWidth &&
      document.querySelector('.sidebar').scrollWidth <= document.querySelector('.sidebar').clientWidth))
    await page.screenshot({ path: path.join(shotDir, 'workbench-' + width + '.png') })
  }
  for (const name of ['地面', '地下', '全景']) {
    const button = page.getByRole('button', { name, exact: true })
    await button.click()
    assert.equal(await button.getAttribute('aria-pressed'), 'true')
  }
  await page.getByText('复位视角').click()
  connected = true
  await page.getByText('刷新').click()
  await page.getByText(/专题点/).waitFor()
  await page.locator('textarea').fill('A')
  await page.getByText('发送').click()
  await page.getByText(/A · 4 m/).waitFor()
  await page.getByText('图文报告', { exact: true }).click()
  await page.getByText('test.pdf').waitFor()
  assert.deepEqual(requests, [
    { topic_id: 'check', revision: 'a', text: 'A', use_ai: false },
    { topic_id: 'check', revision: 'a', kind: 'report_map' },
  ])
  assert.deepEqual([...pageErrors, ...consoleErrors], [])
  console.log('三维视角、桌面布局、空状态、专题切换、问答与导出检查通过')
} finally {
  await browser.close()
}
