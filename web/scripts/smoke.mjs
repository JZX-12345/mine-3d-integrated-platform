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
const failedRequests = []
const queryRequests = []
let step = '打开首页'

page.on('console', (message) => {
  if (message.type() === 'error') consoleErrors.push(message.text())
})
page.on('pageerror', (error) => pageErrors.push(error.message))
page.on('requestfailed', (request) => {
  if (!request.url().includes('favicon')) {
    failedRequests.push(`${request.method()} ${request.url()}：${request.failure()?.errorText ?? '失败'}`)
  }
})
page.on('request', (request) => {
  if (request.method() === 'POST' && request.url().includes('/api/query')) {
    queryRequests.push(request.postDataJSON())
  }
})

async function waitForText(selector, text) {
  await page.waitForFunction(
    ({ selector: targetSelector, expected }) => {
      const element = document.querySelector(targetSelector)
      return Boolean(element && element.textContent?.includes(expected))
    },
    { selector, expected: text },
  )
}

async function submitAndWait(action, expectedText) {
  const responsePromise = page.waitForResponse(
    (response) => response.request().method() === 'POST' && response.url().includes('/api/query'),
  )
  await action()
  const response = await responsePromise
  assert.ok(response.ok(), `接口返回 ${response.status()}：${await response.text()}`)
  await page.locator('.answer-card').waitFor({ state: 'visible' })
  await waitForText('.answer-text', expectedText)
  return response
}

async function layoutIsInsideViewport() {
  return page.evaluate(() => {
    const shell = document.querySelector('.app-shell')
    const workspace = document.querySelector('.workspace')
    const stage = document.querySelector('.stage-card')
    const analysis = document.querySelector('.analysis-panel')
    const side = document.querySelector('.side-panel')
    if (!shell || !workspace || !stage || !side) return { ok: false, reason: '缺少主布局节点' }
    const stageRect = stage.getBoundingClientRect()
    const analysisRect = analysis?.getBoundingClientRect()
    const sideRect = side.getBoundingClientRect()
    const noHorizontalOverflow = document.documentElement.scrollWidth <= window.innerWidth + 1
    const sideWithinViewport = sideRect.right <= window.innerWidth + 1 && sideRect.bottom <= window.innerHeight + 1
    const stageBeforeAnalysis = analysisRect ? stageRect.bottom <= analysisRect.top + 1 : true
    return {
      ok: noHorizontalOverflow && sideWithinViewport && stageBeforeAnalysis,
      noHorizontalOverflow,
      sideWithinViewport,
      stageBeforeAnalysis,
      stageHeight: Math.round(stageRect.height),
      sideWidth: Math.round(sideRect.width),
    }
  })
}

try {
  step = '载入首页与场景'
  await page.goto(baseURL, { waitUntil: 'domcontentloaded' })
  await page.locator('.object-card').waitFor({ state: 'visible', timeout: 20000 })
  await page.waitForFunction(() => document.querySelector('.stage-state') === null)

  assert.equal((await page.locator('h1').innerText()).trim(), '模拟矿井空间信息平台')
  assert.match(await page.locator('.demo-badge').innerText(), /模拟数据/)
  assert.deepEqual(
    (await page.locator('.view-segment button').allInnerTexts()).map((text) => text.trim()),
    ['全景', '地面', '地下'],
  )
  assert.match(await page.locator('.mode-segment').innerText(), /三维场景/)
  assert.match(await page.locator('.mode-segment').innerText(), /二维平面/)
  assert.equal(await page.locator('.quick-question').count(), 8)
  assert.equal(await page.locator('.template-button').count(), 3)
  assert.equal(await page.locator('.report-button').count(), 2)
  assert.match(await page.locator('.template-list').innerText(), /M01[\s\S]*M02[\s\S]*M03/)
  assert.match(await page.locator('.object-card').innerText(), /已测断面[\s\S]*S01/)
  assert.match(await page.locator('.object-card').innerText(), /净宽[\s\S]*4\.20[\s\S]*米/)
  assert.match(await page.locator('.object-card').innerText(), /净高[\s\S]*3\.60[\s\S]*米/)
  assert.equal(queryRequests.length, 0, '初始加载不应触发查询或出图')
  assert.equal(await page.locator('.answer-card').count(), 0)
  assert.equal(await page.locator('.file-link').count(), 0)
  assert.equal(page.url().includes('#'), false)

  const desktopLayout = await layoutIsInsideViewport()
  assert.ok(desktopLayout.ok, `1440×900 布局越界：${JSON.stringify(desktopLayout)}`)
  await page.screenshot({ path: path.join(shotDir, 'workbench-1440x900.png'), fullPage: true })

  step = '固定问题 Q04：只回答，不生成文件'
  const q04Response = await submitAndWait(
    () => page.locator('.quick-question').filter({ hasText: 'Q04' }).click(),
    'S05',
  )
  const q04Body = q04Response.request().postDataJSON()
  assert.equal(q04Body.question, 'Q04')
  assert.equal(q04Body.route, 'R1')
  assert.match(q04Body.text, /哪个已测断面最窄/)
  assert.equal(await page.locator('.file-link').count(), 0, '普通问答不得出现文件')
  assert.match(await page.locator('.no-file-note').innerText(), /未生成文件/)
  assert.match(await page.locator('.object-card h2').innerText(), /S05/)
  assert.match(await page.locator('.mode-chip').innerText(), /规则/)
  await page.waitForFunction(() => document.querySelector('.object-card h2')?.textContent?.trim() === 'S05')

  step = '固定问题 Q06：复用选中断面'
  const q06Response = await submitAndWait(
    () => page.locator('.quick-question').filter({ hasText: 'Q06' }).click(),
    'S05',
  )
  const q06Body = q06Response.request().postDataJSON()
  assert.equal(q06Body.question, 'Q06')
  assert.equal(q06Body.target, 'S05')
  assert.equal(q06Body.route, 'R1')
  assert.match(await page.locator('.answer-text').innerText(), /3\.20[\s\S]*3\.00/)

  step = '切换二维平面并用快速定位联动对象'
  await page.locator('.mode-segment button').filter({ hasText: '二维平面' }).click()
  await page.locator('.plan-map').waitFor({ state: 'visible' })
  await page.waitForFunction(() => {
    const canvas = document.querySelector('.plan-canvas canvas')
    return Boolean(canvas && canvas.clientWidth > 0 && canvas.clientHeight > 0)
  })
  assert.equal(await page.locator('.plan-map .layer-toggle').count(), 3)
  await page.locator('.quick-select-wrap select').selectOption('S02')
  await page.waitForFunction(() => document.querySelector('.object-card h2')?.textContent?.trim() === 'S02')
  assert.match(await page.locator('.object-card').innerText(), /3\.80[\s\S]*3\.40/)
  await page.waitForTimeout(420)
  await page.screenshot({ path: path.join(shotDir, 'plan-map-1440x900.png'), fullPage: true })

  step = '查询范围切换后的 Q06 本地校验'
  const requestCountBeforeValidation = queryRequests.length
  await page.locator('#route-scope').selectOption('R2')
  await page.waitForFunction(() => document.querySelector('.context-chip')?.textContent?.includes('不在当前范围'))
  await page.locator('.quick-question').filter({ hasText: 'Q06' }).click()
  await page.locator('.input-error').waitFor({ state: 'visible' })
  assert.match(await page.locator('.input-error').innerText(), /当前路线内的一个已测断面/)
  assert.equal(queryRequests.length, requestCountBeforeValidation, '缺少断面上下文时不应发起 Q06 请求')
  await page.locator('#route-scope').selectOption('R1')
  await page.waitForFunction(() => document.querySelector('.context-chip')?.textContent?.includes('S02'))
  await page.waitForFunction(() => !document.querySelector('.input-error'))
  await page.locator('#ask-input').fill('')

  step = '横断面与折叠剖面面板'
  await page.locator('#analysis-tab-section').click()
  await page.waitForFunction(() => Boolean(document.querySelector('.chart-host canvas')))
  await page.waitForTimeout(520)
  await page.screenshot({ path: path.join(shotDir, 'section-chart-1440x900.png'), fullPage: true })
  const expandedHeight = await page.locator('.analysis-panel').evaluate((element) => element.getBoundingClientRect().height)
  await page.locator('.collapse-button').click()
  await page.waitForFunction(() => document.querySelector('.analysis-panel')?.classList.contains('is-collapsed'))
  await page.waitForTimeout(320)
  const collapsedHeight = await page.locator('.analysis-panel').evaluate((element) => element.getBoundingClientRect().height)
  assert.ok(collapsedHeight < expandedHeight - 80, '剖面面板应可折叠')
  await page.locator('.collapse-button').click()
  await page.waitForFunction(() => !document.querySelector('.analysis-panel')?.classList.contains('is-collapsed'))
  await page.waitForTimeout(300)
  assert.ok(await page.locator('.quick-grid').isVisible(), '折叠收起后仍应保持问答可用')

  step = '显式 M02 模板出图与文件链接'
  const m02Response = await submitAndWait(
    () => page.locator('.template-button').filter({ hasText: 'M02' }).click(),
    '',
  )
  const m02Body = m02Response.request().postDataJSON()
  assert.match(m02Body.text, /M02/)
  assert.match(m02Body.text, /导出 PDF/)
  assert.equal(m02Body.question, undefined)
  assert.equal(m02Body.target, 'S02')
  await page.locator('.file-link').first().waitFor({ state: 'visible' })
  assert.ok((await page.locator('.file-link').count()) >= 1, '制图后应返回文件链接')
  assert.match(await page.locator('.file-link').first().innerText(), /M02/)
  const fileHref = await page.locator('.file-link').first().getAttribute('href')
  assert.match(fileHref ?? '', /^\/api\/files\//)
  assert.match(await page.locator('.mode-chip').innerText(), /制图/)
  await page.screenshot({ path: path.join(shotDir, 'map-result-1440x900.png'), fullPage: true })

  step = '显式图文报告与多文件返回'
  const reportResponse = await submitAndWait(
    () => page.locator('.report-button.is-primary').click(),
    '报告',
  )
  const reportBody = reportResponse.request().postDataJSON()
  assert.match(reportBody.text, /报告/)
  assert.match(reportBody.text, /位置图/)
  assert.equal(reportBody.question, undefined)
  assert.ok((await page.locator('.file-link').count()) >= 1, '图文报告后应返回文件链接')
  assert.match(await page.locator('.mode-chip').innerText(), /报告/)
  await page.evaluate(() => {
    const files = document.querySelector('.result-files')
    files?.scrollIntoView({ block: 'center' })
  })
  await page.screenshot({ path: path.join(shotDir, 'report-result-1440x900.png'), fullPage: true })

  if (process.env.SMOKE_EXPECT_MOCK_ERRORS === '1') {
    step = '模拟服务错误与重试入口'
    await page.locator('#ask-input').fill('请触发错误')
    const errorResponsePromise = page.waitForResponse(
      (response) => response.request().method() === 'POST' && response.url().includes('/api/query'),
    )
    await page.locator('.send-button').click()
    const errorResponse = await errorResponsePromise
    assert.equal(errorResponse.status(), 503)
    await page.locator('.query-error').waitFor({ state: 'visible' })
    assert.match(await page.locator('.query-error').innerText(), /模拟服务暂时不可用/)
    assert.ok(await page.locator('.retry-button').isVisible(), '失败后应提供重试入口')
    assert.equal(await page.locator('.answer-card').count(), 0)
  }

  step = '1366×768 与 1920×1080 响应式检查'
  await page.setViewportSize({ width: 1366, height: 768 })
  await page.waitForTimeout(380)
  const laptopLayout = await layoutIsInsideViewport()
  assert.ok(laptopLayout.ok, `1366×768 布局越界：${JSON.stringify(laptopLayout)}`)
  await page.screenshot({ path: path.join(shotDir, 'workbench-1366x768.png'), fullPage: true })

  await page.setViewportSize({ width: 1920, height: 1080 })
  await page.waitForTimeout(380)
  const fullHdLayout = await layoutIsInsideViewport()
  assert.ok(fullHdLayout.ok, `1920×1080 布局越界：${JSON.stringify(fullHdLayout)}`)
  await page.screenshot({ path: path.join(shotDir, 'workbench-1920x1080.png'), fullPage: true })

  await page.setViewportSize({ width: 390, height: 844 })
  await page.waitForTimeout(420)
  const mobileOverflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
  assert.ok(mobileOverflow <= 1, `390 像素宽度出现横向溢出：${mobileOverflow}`)
  await page.screenshot({ path: path.join(shotDir, 'workbench-390x844.png'), fullPage: true })

  assert.deepEqual(pageErrors, [], `页面运行错误：${pageErrors.join('；')}`)
  const unexpectedConsoleErrors = consoleErrors.filter(
    (text) => !(process.env.SMOKE_EXPECT_MOCK_ERRORS === '1' && /Failed to load resource.*503/.test(text)),
  )
  assert.deepEqual(unexpectedConsoleErrors, [], `控制台错误：${unexpectedConsoleErrors.join('；')}`)
  assert.deepEqual(failedRequests, [], `资源请求失败：${failedRequests.join('；')}`)

  process.stdout.write(
    `${JSON.stringify(
      {
        ok: true,
        baseURL,
        screenshots: fs.readdirSync(shotDir).filter((name) => name.endsWith('.png')),
        layouts: { desktop: desktopLayout, laptop: laptopLayout, fullHd: fullHdLayout },
        queryCount: queryRequests.length,
      },
      null,
      2,
    )}\n`,
  )
} catch (error) {
  try {
    await page.screenshot({ path: path.join(shotDir, 'smoke-failure.png'), fullPage: true })
  } catch {
    // 保存失败现场并非必要。
  }
  process.stderr.write(`界面冒烟测试失败（${step}）：${error instanceof Error ? error.stack : String(error)}\n`)
  process.stderr.write(`页面错误：${JSON.stringify(pageErrors)}\n控制台错误：${JSON.stringify(consoleErrors)}\n失败请求：${JSON.stringify(failedRequests)}\n`)
  process.exitCode = 1
} finally {
  await browser.close()
}
