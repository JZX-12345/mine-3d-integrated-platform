import fs from 'node:fs'
import path from 'node:path'
import process from 'node:process'
import { fileURLToPath } from 'node:url'
import {
  VIEWPORTS,
  analyzeItems,
  extractStateInPage,
  launchBrowser,
  openAuditPage,
  sourceSnapshot,
  validateState,
  waitForAppReady,
  waitForChartText,
  waitForPlanText,
} from './uicheck-lib.mjs'
import {
  buildStyleAuditReport,
  collectSectionTabSnapshot,
  collectStyleSnapshot,
  styleAuditToText,
} from './style-audit.mjs'

const scriptDir = path.dirname(fileURLToPath(import.meta.url))
const webRoot = path.resolve(scriptDir, '../..')
const reportDir = path.join(webRoot, 'test-results', 'ui-check')
const evidenceDir = path.join(reportDir, 'evidence')
fs.mkdirSync(reportDir, { recursive: true })
fs.mkdirSync(evidenceDir, { recursive: true })

function parseArgs(argv) {
  const args = {}
  for (let i = 0; i < argv.length; i += 1) {
    const token = argv[i]
    if (!token.startsWith('--')) continue
    const [key, inline] = token.slice(2).split('=')
    if (inline !== undefined) args[key] = inline
    else if (argv[i + 1] && !argv[i + 1].startsWith('--')) args[key] = argv[++i]
    else args[key] = true
  }
  return args
}

const args = parseArgs(process.argv.slice(2))
const baseURL = String(args['base-url'] || process.env.UI_BASE_URL || 'http://127.0.0.1:5173').replace(/\/+$/, '')
const label = String(args.label || 'current')
const skipSelfTest = Boolean(args['skip-self-test'])
const runStyles = !Boolean(args['text-only'])
const sourceWebRoot = args['source-web-root'] || webRoot
const requestedViewports = args.viewports
  ? String(args.viewports)
      .split(',')
      .map((name) => VIEWPORTS.find((viewport) => viewport.name === name.trim()))
      .filter(Boolean)
  : VIEWPORTS

const startedAt = new Date().toISOString()
const beforeSource = sourceSnapshot(sourceWebRoot, label)
const result = {
  meta: {
    label,
    baseURL,
    startedAt,
    finishedAt: null,
    node: process.version,
    platform: process.platform,
    viewports: requestedViewports,
    scope: {
      states: ['default-3d', 'q04-3d', '2d-after-q04'],
      viewports: ['1366x768', '1440x900', '1920x1080'],
      note: '仅桌面工作台；按 DESIGN.md 不纳入手机端布局。',
    },
    source: { before: beforeSource, after: null, changedDuringRun: null },
  },
  states: {},
  selftest: null,
}

const browser = await launchBrowser()

async function captureState(page, { viewport, stateName, settleMs = 0 }) {
  if (settleMs > 0) await page.waitForTimeout(settleMs)
  const raw = await page.evaluate(extractStateInPage)
  const analysis = analyzeItems(raw.items)
  const validation = validateState(raw, {
    total: raw.items.length,
  })
  await page.screenshot({
    path: path.join(evidenceDir, `${label}-${viewport.name}-${stateName}.png`),
    fullPage: false,
  })
  return {
    ...raw,
    analysis,
    validation,
    summary: {
      total: raw.total,
      byCategory: raw.byCategory,
      outOfBounds: analysis.outOfBounds.length,
      overlaps: analysis.overlaps.length,
      nearMisses: analysis.nearMisses.length,
    },
  }
}

function buildTextSummary(report) {
  const lines = []
  lines.push(`# Text geometry audit — ${report.meta.label}`)
  lines.push(`generated: ${report.meta.startedAt} → ${report.meta.finishedAt}`)
  lines.push(`baseURL: ${report.meta.baseURL}`)
  lines.push(`scope: ${report.meta.scope.states.join(', ')}; ${report.meta.scope.note}`)
  lines.push(`source changedDuringRun: ${report.meta.source.changedDuringRun}`)
  lines.push('')
  for (const [viewportName, viewport] of Object.entries(report.states)) {
    lines.push(`## ${viewportName} (OL probe=${viewport.olPatchApplied})`)
    for (const [stateName, state] of Object.entries(viewport.states)) {
      const e = state.diagnostics.echarts
      const o = state.diagnostics.openlayers
      const ov = state.diagnostics.overlay
      lines.push(`### ${stateName}`)
      lines.push(`  measured=${state.total} | ${Object.entries(state.byCategory).map(([k, n]) => `${k}=${n}`).join(', ')} | validation=${state.validation.ok ? 'OK' : 'FAIL'}`)
      if (e) {
        const labels = e.optionAudit.series || []
        lines.push(`  ECharts: zrender=${e.zrenderTextCount}, canvas fillText=${e.canvasTextOps}; axisLabelFont=${e.optionAudit.xAxis?.axisLabelFontSize}/${e.optionAudit.yAxis?.axisLabelFontSize}; series=${labels.map((s) => `${s.name}:${s.type} label.show=${s.label?.show ?? '-'} fontSize=${s.label?.fontSize ?? '-'}${s.markLine ? ` markLine.label.show=${s.markLine.label?.show ?? '-'}` : ''}`).join(' | ')}`)
      }
      if (o) lines.push(`  OpenLayers: drawn=${o.extractedCount}, canvas text ops=${o.canvasTextOps}, declared label features=${o.featureLabelCount}, feature-matched=${o.matchedFeatureLabels}`)
      if (ov) lines.push(`  3D HTML labels: visible=${ov.mineVisible}/${ov.mineTotal}; stage text runs=${ov.stageTextRuns}; 2D HTML runs=${ov.planTextRuns}; select values=${ov.controlRuns}`)
      lines.push(`  out-of-bounds=${state.analysis.outOfBounds.length}; overlaps=${state.analysis.overlaps.length}; near-misses(≤6px)=${state.analysis.nearMisses.length}`)
      for (const finding of state.analysis.outOfBounds) {
        lines.push(`  [OOB:${finding.severity}] "${finding.text}" ${finding.selector} container=${finding.container} overflow=${finding.overflow.maxPx}px edges=${finding.overflow.edges.join(',')}`)
      }
      for (const finding of state.analysis.overlaps) {
        lines.push(`  [OVERLAP:${finding.severity}] "${finding.a.text}" (${finding.a.kind}) × "${finding.b.text}" (${finding.b.kind}) intersection=${finding.intersection.width}×${finding.intersection.height}px (${Math.round(finding.fractionOfSmaller * 100)}% of smaller)`)
      }
      for (const near of state.analysis.nearMisses.slice(0, 5)) {
        lines.push(`  [near:${near.gapPx}px] "${near.a.text}" × "${near.b.text}"`)
      }
      lines.push('')
    }
  }
  if (report.selftest) {
    lines.push('## Injected self-test')
    lines.push(`  ok=${report.selftest.ok}`)
    for (const check of report.selftest.checks) lines.push(`  [${check.ok ? 'PASS' : 'FAIL'}] ${check.name}: ${check.detail}`)
    lines.push('')
  }
  return lines.join('\n') + '\n'
}

async function runViewport(viewport) {
  const { context, page, olPatch } = await openAuditPage(browser, viewport)
  const consoleErrors = []
  const pageErrors = []
  page.on('console', (message) => {
    if (message.type() === 'error') consoleErrors.push(message.text())
  })
  page.on('pageerror', (error) => pageErrors.push(error.message))
  const viewportResult = {
    viewport: { name: viewport.name, width: viewport.width, height: viewport.height },
    olPatchApplied: null,
    states: {},
    styleStates: {},
    errors: { consoleErrors, pageErrors },
  }
  try {
    await page.goto(baseURL, { waitUntil: 'domcontentloaded' })
    await waitForAppReady(page)
    // Allow the Three.js scene, label collision layout and chart entrance
    // animation to settle before reading positions.
    await page.waitForTimeout(2200)
    viewportResult.olPatchApplied = olPatch()

    viewportResult.states['default-3d'] = await captureState(page, {
      viewport,
      stateName: 'default-3d',
    })
    if (runStyles) viewportResult.styleStates.default = await collectStyleSnapshot(page)

    const responsePromise = page.waitForResponse(
      (response) => response.request().method() === 'POST' && response.url().includes('/api/query'),
    )
    await page.locator('.quick-question').filter({ hasText: 'Q04' }).click()
    const response = await responsePromise
    if (!response.ok()) throw new Error(`Q04 /api/query 返回 ${response.status()}`)
    await page.locator('.answer-card').waitFor({ state: 'visible' })
    await page.waitForFunction(() => document.querySelector('.object-card h2')?.textContent?.trim() === 'S05')
    await waitForChartText(page, 'S05')
    // Q04 triggers the 820 ms camera focus animation; wait past it so the
    // HTML label collision layout is deterministic.
    await page.waitForTimeout(1800)
    viewportResult.states['q04-3d'] = await captureState(page, {
      viewport,
      stateName: 'q04-3d',
    })
    if (runStyles) viewportResult.styleStates.q04 = await collectStyleSnapshot(page)

    await page.locator('.mode-segment button').filter({ hasText: '二维平面' }).click()
    await page.locator('.plan-map').waitFor({ state: 'visible' })
    await waitForPlanText(page)
    await page.waitForTimeout(1300)
    viewportResult.states['2d-after-q04'] = await captureState(page, {
      viewport,
      stateName: '2d',
    })
    if (runStyles) viewportResult.styleStates['2d'] = await collectStyleSnapshot(page)

    if (runStyles) {
      viewportResult.styleStates.section = await collectSectionTabSnapshot(page, { viewport, evidenceDir, label })
    }
  } catch (error) {
    viewportResult.error = error instanceof Error ? error.stack || error.message : String(error)
    try {
      await page.screenshot({ path: path.join(evidenceDir, `${label}-${viewport.name}-error.png`), fullPage: false })
    } catch {
      // best effort
    }
    throw error
  } finally {
    await context.close()
  }
  return viewportResult
}

async function runSelfTest() {
  const viewport = { name: '1440x900', width: 1440, height: 900 }
  const { context, page } = await openAuditPage(browser, viewport)
  const out = {
    startedAt: new Date().toISOString(),
    viewport,
    ok: false,
    checks: [],
    clean: null,
    injected: null,
    removed: null,
  }
  const addCheck = (name, ok, detail) => {
    out.checks.push({ name, ok: Boolean(ok), detail })
  }
  try {
    await page.goto(baseURL, { waitUntil: 'domcontentloaded' })
    await waitForAppReady(page)
    await page.waitForTimeout(1800)

    const measure = async (tag) => {
      const raw = await page.evaluate(extractStateInPage)
      const analysis = analyzeItems(raw.items)
      return {
        tag,
        total: raw.total,
        byCategory: raw.byCategory,
        items: raw.items,
        outOfBounds: analysis.outOfBounds,
        overlaps: analysis.overlaps,
        findings: analysis.findings,
      }
    }
    const clean = await measure('clean')
    out.clean = { total: clean.total, byCategory: clean.byCategory, outOfBounds: clean.outOfBounds.length, overlaps: clean.overlaps.length }

    // Three known defects, injected only into the live page's temporary DOM:
    // 1) a text label that clearly overflows its stage container,
    // 2) two labels placed on top of each other,
    // 3) an SVG <text> label that runs outside its SVG/chart box.
    // A fourth element is the overlapping partner; total +4 measured items.
    await page.evaluate(() => {
      const stage = document.querySelector('.stage-card')
      if (!stage) throw new Error('self-test: .stage-card missing')
      const layer = document.createElement('div')
      layer.id = 'uicheck-selftest-layer'
      layer.style.cssText = 'position:absolute;inset:0;z-index:9999;pointer-events:none;'
      layer.innerHTML = [
        '<div data-uicheck-test="overflow" style="position:absolute;left:calc(100% - 120px);top:140px;width:290px;color:#fff;background:#1d252c;font:14px/1.4 sans-serif;white-space:nowrap;padding:2px 6px;border-radius:4px;">已知问题一：这段文字明确溢出容器右边界</div>',
        '<div data-uicheck-test="overlap-a" style="position:absolute;left:310px;top:280px;color:#fff;background:#243b2a;font:14px/1.4 sans-serif;white-space:nowrap;padding:4px 8px;border-radius:4px;">已知重叠标签甲</div>',
        '<div data-uicheck-test="overlap-b" style="position:absolute;left:340px;top:294px;color:#fff;background:#3a2633;font:14px/1.4 sans-serif;white-space:nowrap;padding:4px 8px;border-radius:4px;">已知重叠标签乙</div>',
        '<svg data-uicheck-test="outside-svg" width="140" height="32" viewBox="0 0 140 32" style="position:absolute;left:720px;top:130px;overflow:visible"><text x="100" y="22" font-size="14" fill="#ffffff" font-family="sans-serif">SVG 标签出界</text></svg>',
      ].join('')
      stage.appendChild(layer)
    })
    await page.waitForTimeout(120)
    await page.screenshot({ path: path.join(evidenceDir, `${label}-selftest-injected-1440x900.png`), fullPage: false })
    const injected = await measure('injected')
    const has = (findings, predicate) => findings.some(predicate)
    const overflowFinding = injected.outOfBounds.find((finding) => finding.selector.includes('data-uicheck-test="overflow"') && finding.overflow.edges.includes('right'))
    const svgFinding = injected.outOfBounds.find((finding) => finding.selector.includes('data-uicheck-test="outside-svg"'))
    const overlapFinding = injected.overlaps.find((finding) => {
      const selectors = [finding.a.selector, finding.b.selector]
      return selectors.some((s) => s.includes('data-uicheck-test="overlap-a"')) && selectors.some((s) => s.includes('data-uicheck-test="overlap-b"'))
    })
    out.injected = {
      total: injected.total,
      byCategory: injected.byCategory,
      outOfBounds: injected.outOfBounds,
      overlaps: injected.overlaps,
      overflowFinding,
      svgFinding,
      overlapFinding,
    }
    addCheck('注入前有可见文字被量到', clean.total > 0, clean.total)
    addCheck('注入后文字数量恰好 +4（溢出1 + 重叠2 + SVG 1）', injected.total === clean.total + 4, `${clean.total} -> ${injected.total}`)
    addCheck('检出：文字溢出所属容器右边界', Boolean(overflowFinding), overflowFinding ? `overflow right ${overflowFinding.overflow.right}px` : '未检出')
    addCheck('检出：两个标签互相重叠', Boolean(overlapFinding), overlapFinding ? `intersection ${overlapFinding.intersection.width}×${overlapFinding.intersection.height}px` : '未检出')
    addCheck('检出：SVG 标签超出其图表/SVG 容器', Boolean(svgFinding), svgFinding ? `overflow right ${svgFinding.overflow.right}px` : '未检出')

    await page.evaluate(() => document.querySelector('#uicheck-selftest-layer')?.remove())
    await page.waitForTimeout(120)
    const removed = await measure('removed')
    out.removed = { total: removed.total, byCategory: removed.byCategory, outOfBounds: removed.outOfBounds.length, overlaps: removed.overlaps.length }
    const removedHasTest = removed.items.some((item) => String(item.selector).includes('data-uicheck-test'))
    addCheck('移除注入后数量恢复', removed.total === clean.total, `${clean.total} -> ${removed.total}`)
    addCheck('移除注入后不再有测试元素/测试问题', !removedHasTest && removed.outOfBounds.every((finding) => !finding.selector.includes('data-uicheck-test')) && removed.overlaps.every((finding) => !`${finding.a.selector} ${finding.b.selector}`.includes('data-uicheck-test')), `out=${removed.outOfBounds.length} overlaps=${removed.overlaps.length}`)
    addCheck(
      '移除注入后与干净基线一致',
      removed.total === clean.total &&
        removed.outOfBounds.length === clean.outOfBounds.length &&
        removed.overlaps.length === clean.overlaps.length,
      `clean: ${clean.total}/${clean.outOfBounds.length}/${clean.overlaps.length}; removed: ${removed.total}/${removed.outOfBounds.length}/${removed.overlaps.length}`,
    )
    out.ok = out.checks.every((check) => check.ok)
  } catch (error) {
    out.error = error instanceof Error ? error.stack || error.message : String(error)
    out.ok = false
  } finally {
    await context.close()
  }
  out.finishedAt = new Date().toISOString()
  return out
}

try {
  for (const viewport of requestedViewports) {
    process.stdout.write(`[measure-text] ${label} ${viewport.name} ...\n`)
    result.states[viewport.name] = await runViewport(viewport)
    const stateSummaries = Object.fromEntries(
      Object.entries(result.states[viewport.name].states).map(([name, state]) => [
        name,
        {
          total: state.total,
          byCategory: state.byCategory,
          outOfBounds: state.analysis.outOfBounds.length,
          overlaps: state.analysis.overlaps.length,
          validationOk: state.validation.ok,
        },
      ]),
    )
    process.stdout.write(`  ${JSON.stringify(stateSummaries)}\n`)
  }
  if (!skipSelfTest) {
    process.stdout.write('[measure-text] self-test (temporary DOM injection) ...\n')
    result.selftest = await runSelfTest()
    process.stdout.write(`  selftest ok=${result.selftest.ok} checks=${result.selftest.checks.map((c) => `${c.name}:${c.ok}`).join(' | ')}\n`)
  }
} finally {
  await browser.close()
}

result.meta.finishedAt = new Date().toISOString()
result.meta.source.after = sourceSnapshot(sourceWebRoot, label)
result.meta.source.changedDuringRun = JSON.stringify(result.meta.source.before.hashes) !== JSON.stringify(result.meta.source.after.hashes)

const rawPath = path.join(reportDir, `${label}-measure-text.json`)

let styleReport = null
if (runStyles) {
  styleReport = buildStyleAuditReport({
    label,
    baseURL,
    viewportResults: result.states,
    startedAt,
  })
  styleReport.meta.source = result.meta.source
  styleReport.meta.viewports = requestedViewports
  fs.writeFileSync(path.join(reportDir, `${label}-computed-style-audit.json`), JSON.stringify(styleReport, null, 2))
  fs.writeFileSync(path.join(reportDir, `${label}-computed-style-audit.txt`), styleAuditToText(styleReport))
  for (const viewport of Object.values(result.states)) delete viewport.styleStates
}

fs.writeFileSync(rawPath, JSON.stringify(result, null, 2))
fs.writeFileSync(path.join(reportDir, `${label}-measure-text.txt`), buildTextSummary(result))
const selftestPath = path.join(reportDir, `${label}-selftest.json`)
if (result.selftest) fs.writeFileSync(selftestPath, JSON.stringify(result.selftest, null, 2))
process.stdout.write(`[measure-text] wrote ${rawPath}\n`)
if (result.meta.source.changedDuringRun) {
  process.stderr.write('[measure-text] WARNING: web/src changed while the run was active; see meta.source.before/after.\n')
}
if (result.selftest && !result.selftest.ok) process.exitCode = 1
if (Object.values(result.states).some((viewport) => viewport.error)) process.exitCode = 1
const stateIssueCount = Object.values(result.states).reduce((total, viewport) => {
  return (
    total +
    Object.values(viewport.states).reduce((subtotal, state) => {
      return (
        subtotal +
        state.analysis.outOfBounds.length +
        state.analysis.overlaps.length +
        (state.validation.ok ? 0 : 1)
      )
    }, 0)
  )
}, 0)
if (stateIssueCount > 0) {
  process.stderr.write(`[measure-text] ${stateIssueCount} 个出界/重叠/采集校验问题；详见 ${rawPath}\n`)
  process.exitCode = 1
}
