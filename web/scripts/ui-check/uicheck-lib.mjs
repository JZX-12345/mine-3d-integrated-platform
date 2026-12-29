import crypto from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'
import process from 'node:process'
import { chromium } from 'playwright-core'

export const BROWSER_ARGS = [
  '--ignore-gpu-blocklist',
  '--enable-webgl',
  '--enable-unsafe-swiftshader',
  '--use-angle=swiftshader',
  '--disable-dev-shm-usage',
]

export const VIEWPORTS = [
  { name: '1366x768', width: 1366, height: 768 },
  { name: '1440x900', width: 1440, height: 900 },
  { name: '1920x1080', width: 1920, height: 1080 },
]

export function findBrowser() {
  const candidates = [
    process.env.SMOKE_BROWSER,
    'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
    'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe',
    'C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe',
  ].filter(Boolean)
  return candidates.find((candidate) => fs.existsSync(candidate))
}

export async function launchBrowser() {
  const executablePath = findBrowser()
  if (!executablePath) throw new Error('未找到 Chrome/Edge；请设置 SMOKE_BROWSER。')
  return chromium.launch({ executablePath, headless: true, args: BROWSER_ARGS })
}

export function sha256File(filePath) {
  if (!fs.existsSync(filePath)) return null
  return crypto.createHash('sha256').update(fs.readFileSync(filePath)).digest('hex')
}

export function sourceSnapshot(webRoot, sourceLabel) {
  const files = [
    'src/App.vue',
    'src/MineScene.vue',
    'src/components/AnalysisPanel.vue',
    'src/components/PlanMap.vue',
    'src/components/SceneBoundary.vue',
    'src/styles/base.css',
    'src/utils/scene.ts',
    'scripts/smoke.mjs',
  ]
  const hashes = {}
  for (const rel of files) {
    hashes[rel] = sha256File(path.join(webRoot, rel))
  }
  return {
    label: sourceLabel,
    capturedAt: new Date().toISOString(),
    webRoot,
    hashes,
  }
}

// This function is serialized into the page. It records the final canvas frame
// (text, transform, metrics) and filled label backgrounds for ECharts and
// OpenLayers without touching application source.
export function installCanvasAudit() {
  const audit = {
    frames: {},
    refs: new Map(),
    canvasInfo: {},
    nextId: 0,
  }
  window.__uicheckCanvasAudit = audit
  const proto = CanvasRenderingContext2D.prototype
  const orig = {
    beginPath: proto.beginPath,
    moveTo: proto.moveTo,
    lineTo: proto.lineTo,
    rect: proto.rect,
    fill: proto.fill,
    fillRect: proto.fillRect,
    clearRect: proto.clearRect,
    fillText: proto.fillText,
    strokeText: proto.strokeText,
  }
  let pathBox = { minX: Infinity, minY: Infinity, maxX: -Infinity, maxY: -Infinity }
  const resetPath = () => {
    pathBox = { minX: Infinity, minY: Infinity, maxX: -Infinity, maxY: -Infinity }
  }
  const canvasId = (ctx) => {
    const canvas = ctx.canvas
    if (canvas.__uicheckCanvasId) return canvas.__uicheckCanvasId
    const id = `canvas-${++audit.nextId}`
    canvas.__uicheckCanvasId = id
    audit.refs.set(id, canvas)
    audit.canvasInfo[id] = {
      width: canvas.width,
      height: canvas.height,
      createdAt: new Date().toISOString(),
    }
    return id
  }
  const addPoint = (ctx, x, y) => {
    if (!ctx.canvas.isConnected) return
    const t = ctx.getTransform()
    const px = t.a * x + t.c * y + t.e
    const py = t.b * x + t.d * y + t.f
    pathBox.minX = Math.min(pathBox.minX, px)
    pathBox.minY = Math.min(pathBox.minY, py)
    pathBox.maxX = Math.max(pathBox.maxX, px)
    pathBox.maxY = Math.max(pathBox.maxY, py)
  }
  const record = (ctx, op) => {
    if (!ctx.canvas.isConnected) return
    const id = canvasId(ctx)
    if (!audit.frames[id]) audit.frames[id] = []
    audit.frames[id].push(op)
  }
  proto.beginPath = function () {
    resetPath()
    return orig.beginPath.apply(this, arguments)
  }
  for (const method of ['moveTo', 'lineTo']) {
    proto[method] = function (x, y) {
      addPoint(this, x, y)
      return orig[method].apply(this, arguments)
    }
  }
  proto.rect = function (x, y, w, h) {
    addPoint(this, x, y)
    addPoint(this, x + w, y + h)
    return orig.rect.apply(this, arguments)
  }
  proto.clearRect = function () {
    if (this.canvas.isConnected) {
      const id = canvasId(this)
      audit.frames[id] = []
    }
    return orig.clearRect.apply(this, arguments)
  }
  proto.fill = function () {
    if (this.canvas.isConnected && Number.isFinite(pathBox.minX)) {
      const rect = this.canvas.getBoundingClientRect()
      record(this, {
        type: 'fill',
        fillStyle: String(this.fillStyle),
        x: pathBox.minX + rect.x,
        y: pathBox.minY + rect.y,
        w: pathBox.maxX - pathBox.minX,
        h: pathBox.maxY - pathBox.minY,
      })
    }
    return orig.fill.apply(this, arguments)
  }
  proto.fillRect = function (x, y, w, h) {
    if (this.canvas.isConnected) {
      const rect = this.canvas.getBoundingClientRect()
      const t = this.getTransform()
      const px = t.a * x + t.c * y + t.e
      const py = t.b * x + t.d * y + t.f
      record(this, {
        type: 'fillRect',
        fillStyle: String(this.fillStyle),
        x: px + rect.x,
        y: py + rect.y,
        w: w * t.a,
        h: h * t.d,
      })
    }
    return orig.fillRect.apply(this, arguments)
  }
  proto.fillText = function (text, x, y) {
    if (this.canvas.isConnected) {
      const rect = this.canvas.getBoundingClientRect()
      const t = this.getTransform()
      const metrics = this.measureText(String(text))
      record(this, {
        type: 'text',
        text: String(text),
        x,
        y,
        maxWidth: arguments.length > 3 ? arguments[3] : undefined,
        font: this.font,
        align: this.textAlign,
        baseline: this.textBaseline,
        fillStyle: String(this.fillStyle),
        transform: [t.a, t.b, t.c, t.d, t.e, t.f],
        canvasRect: { x: rect.x, y: rect.y, w: rect.width, h: rect.height },
        metrics: {
          width: metrics.width,
          ascent: metrics.actualBoundingBoxAscent,
          descent: metrics.actualBoundingBoxDescent,
          fontAscent: metrics.fontBoundingBoxAscent,
          fontDescent: metrics.fontBoundingBoxDescent,
        },
      })
    }
    return orig.fillText.apply(this, arguments)
  }
  // Not expected in this app, but keeps a record if a future chart uses it.
  proto.strokeText = function (text, x, y) {
    if (this.canvas.isConnected) {
      const rect = this.canvas.getBoundingClientRect()
      const t = this.getTransform()
      const metrics = this.measureText(String(text))
      record(this, {
        type: 'strokeText',
        text: String(text),
        x,
        y,
        font: this.font,
        align: this.textAlign,
        baseline: this.textBaseline,
        strokeStyle: String(this.strokeStyle),
        transform: [t.a, t.b, t.c, t.d, t.e, t.f],
        canvasRect: { x: rect.x, y: rect.y, w: rect.width, h: rect.height },
        metrics: {
          width: metrics.width,
          ascent: metrics.actualBoundingBoxAscent,
          descent: metrics.actualBoundingBoxDescent,
        },
      })
    }
    return orig.strokeText.apply(this, arguments)
  }
}

// In dev mode Vite pre-bundles OpenLayers as ol_Map__js.js. The test route wraps
// only that module's default export so we can read map feature/style metadata;
// no application source file is changed. If OL internals change, measurement
// still works from the canvas fillText stream without this metadata.
export async function attachOpenLayersProbe(context) {
  let patched = false
  await context.route(/\/node_modules\/\.vite\/deps\/ol_Map__js\.js(?:\?|$)/, async (route) => {
    const response = await route.fetch()
    let body = await response.text()
    const pattern = /export\s*\{\s*Map_default as default\s*\};?/
    if (pattern.test(body)) {
      body = body.replace(
        pattern,
        [
          'const __UicheckMap = class extends Map_default {',
          '  constructor(...args) { super(...args); (window.__uicheckOlMaps = window.__uicheckOlMaps || []).push(this); }',
          '};',
          'export { __UicheckMap as default };',
        ].join('\n'),
      )
      patched = true
    }
    const headers = { ...response.headers() }
    delete headers['content-encoding']
    delete headers['content-length']
    await route.fulfill({ status: response.status(), headers, body })
  })
  return () => patched
}

export async function openAuditPage(browser, viewport) {
  const context = await browser.newContext({
    viewport: { width: viewport.width, height: viewport.height },
    deviceScaleFactor: 1,
    locale: 'zh-CN',
    colorScheme: 'dark',
    extraHTTPHeaders: {
      'Cache-Control': 'no-cache',
      Pragma: 'no-cache',
    },
  })
  const olPatch = await attachOpenLayersProbe(context)
  await context.addInitScript(installCanvasAudit)
  const page = await context.newPage()
  page.setDefaultTimeout(20000)
  return { context, page, olPatch }
}

export async function waitForAppReady(page) {
  await page.locator('.object-card').waitFor({ state: 'visible' })
  await page.waitForFunction(() => document.querySelector('.stage-state') === null)
  await page.waitForFunction(() => {
    const audit = window.__uicheckCanvasAudit
    if (!audit) return false
    for (const [id, ops] of Object.entries(audit.frames || {})) {
      const canvas = audit.refs.get(id)
      if (canvas?.closest('.chart-host') && ops.some((op) => op.type === 'text')) return true
    }
    return false
  })
}

export async function waitForChartText(page, needle) {
  await page.waitForFunction((expected) => {
    const audit = window.__uicheckCanvasAudit
    if (!audit) return false
    for (const [id, ops] of Object.entries(audit.frames || {})) {
      const canvas = audit.refs.get(id)
      if (!canvas?.closest('.chart-host')) continue
      if (!expected) return ops.some((op) => op.type === 'text')
      if (ops.some((op) => op.type === 'text' && String(op.text).includes(expected))) return true
    }
    return false
  }, needle || '')
}

export async function waitForPlanText(page) {
  await page.waitForFunction(() => {
    const host = document.querySelector('.plan-canvas')
    if (!host) return false
    const audit = window.__uicheckCanvasAudit
    if (!audit) return false
    return [...host.querySelectorAll('canvas')].some((canvas) => {
      const id = canvas.__uicheckCanvasId
      return id && (audit.frames[id] || []).some((op) => op.type === 'text')
    })
  })
}

// Serialized into the page. Collects every visible overlay / scripted label for
// the current state, with full visual boxes and clipping-aware visible boxes.
export async function extractStateInPage() {
  const audit = window.__uicheckCanvasAudit || { frames: {}, refs: new Map() }
  const round = (value, digits = 2) => Number(Number(value).toFixed(digits))
  const makeRect = (left, top, width, height) => ({
    x: round(left),
    y: round(top),
    width: round(width),
    height: round(height),
    left: round(left),
    top: round(top),
    right: round(left + width),
    bottom: round(top + height),
  })
  const fromDomRect = (r) => makeRect(r.left, r.top, r.width, r.height)
  const area = (r) => Math.max(0, r.width) * Math.max(0, r.height)
  const intersectRect = (a, b) => {
    const left = Math.max(a.left, b.left)
    const top = Math.max(a.top, b.top)
    const right = Math.min(a.right, b.right)
    const bottom = Math.min(a.bottom, b.bottom)
    if (right <= left || bottom <= top) return null
    return makeRect(left, top, right - left, bottom - top)
  }
  const containsPoint = (r, x, y, tolerance = 0) =>
    x >= r.left - tolerance && x <= r.right + tolerance && y >= r.top - tolerance && y <= r.bottom + tolerance
  const cleanText = (value) => String(value ?? '').replace(/\s+/g, ' ').trim()
  const shortSelector = (el) => {
    if (!el) return ''
    if (el.id) return `#${CSS.escape(el.id)}`
    let selector = el.tagName.toLowerCase()
    for (const attr of ['data-mine-label', 'data-uicheck-test']) {
      if (el.hasAttribute(attr)) selector += `[${attr}="${String(el.getAttribute(attr)).replace(/"/g, '\\"')}"]`
    }
    const classes = [...el.classList].filter((name) => !name.startsWith('data-v-')).slice(0, 3)
    if (classes.length > 0) selector += `.${classes.map((name) => CSS.escape(name)).join('.')}`
    return selector
  }
  const isRendered = (el) => {
    if (!(el instanceof Element)) return false
    if (el.closest('script, style, noscript, template')) return false
    if (typeof el.checkVisibility === 'function') {
      try {
        if (!el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) return false
      } catch {
        // older Chromium fallback below
      }
    }
    for (let node = el; node && node instanceof Element; node = node.parentElement) {
      const style = getComputedStyle(node)
      if (style.display === 'none' || style.visibility === 'hidden' || style.visibility === 'collapse') return false
      if (Number(style.opacity) === 0) return false
    }
    const r = el.getBoundingClientRect()
    return r.width >= 0.5 && r.height >= 0.5
  }
  const clipAgainstAncestors = (baseRect, element, options = {}) => {
    let visible = { ...baseRect }
    const start = options.includeSelf ? element : element?.parentElement
    for (let node = start; node && node instanceof Element; node = node.parentElement) {
      const style = getComputedStyle(node)
      const clipsX = style.overflowX !== 'visible'
      const clipsY = style.overflowY !== 'visible'
      if (!clipsX && !clipsY) continue
      if (node === document.documentElement || node === document.body) continue
      const r = node.getBoundingClientRect()
      const next = {
        ...visible,
        left: clipsX ? Math.max(visible.left, r.left) : visible.left,
        right: clipsX ? Math.min(visible.right, r.right) : visible.right,
        top: clipsY ? Math.max(visible.top, r.top) : visible.top,
        bottom: clipsY ? Math.min(visible.bottom, r.bottom) : visible.bottom,
      }
      if (next.right <= next.left || next.bottom <= next.top) return null
      visible = { ...next, x: next.left, y: next.top, width: next.right - next.left, height: next.bottom - next.top }
    }
    return visible
  }
  const parentInfo = (el) => {
    const cs = el ? getComputedStyle(el) : null
    return cs
      ? {
          fontFamily: cs.fontFamily,
          fontSize: parseFloat(cs.fontSize),
          fontWeight: cs.fontWeight,
          lineHeight: cs.lineHeight,
          color: cs.color,
        }
      : {}
  }

  const items = []
  const diagnostics = {
    errors: [],
    echarts: null,
    openlayers: null,
    overlay: {},
    svg: {},
  }

  // -----------------------------------------------------------------------
  // 1. ECharts canvas (zrender display list = actual laid-out text; fillText =
  //    independent count check).
  // -----------------------------------------------------------------------
  const chartHost = document.querySelector('.chart-host')
  if (chartHost && isRendered(chartHost)) {
    try {
      const entry = performance
        .getEntriesByType('resource')
        .map((entry) => entry.name)
        .find((url) => /\/echarts_core(?:\.js)?(?:\?|$)/.test(new URL(url).pathname))
      if (!entry) throw new Error('未找到 echarts_core 模块资源')
      const mod = await import(new URL(entry).pathname + new URL(entry).search)
      const instance = mod.getInstanceByDom(chartHost)
      if (!instance) throw new Error('echarts.getInstanceByDom 返回空')
      const zr = instance.getZr()
      const list = zr.storage.getDisplayList(true)
      const option = instance.getOption()
      const hostRect = fromDomRect(chartHost.getBoundingClientRect())
      const hostClip = clipAgainstAncestors(hostRect, chartHost, { includeSelf: true })
      const globalRect = (el) => {
        try {
          const r = el.getBoundingRect().clone()
          const t = el.getComputedTransform?.()
          if (t) r.applyTransform(t)
          return { x: r.x, y: r.y, w: r.width, h: r.height }
        } catch {
          return null
        }
      }
      let tspans = 0
      for (const el of list) {
        if (el.type !== 'tspan' || el.invisible || el.ignore) continue
        const text = cleanText(el.style?.text)
        if (!text) continue
        const local = globalRect(el)
        if (!local) continue
        let boxLocal = local
        let parent = el.parent
        let background = null
        let backgroundRadius = null
        if (parent && parent.type === 'text') {
          const bg = parent.style?.backgroundColor
          if (bg && bg !== 'transparent' && bg !== 'rgba(0, 0, 0, 0)') {
            const pr = globalRect(parent)
            if (pr) {
              boxLocal = pr
              background = String(bg)
              backgroundRadius = parent.style?.borderRadius ?? null
            }
          }
          parent = null
        }
        tspans += 1
        const box = makeRect(hostRect.left + boxLocal.x, hostRect.top + boxLocal.y, boxLocal.w, boxLocal.h)
        const glyphBox = makeRect(hostRect.left + local.x, hostRect.top + local.y, local.w, local.h)
        const clipped = hostClip ? intersectRect(box, hostClip) : null
        if (!clipped || area(clipped) <= 0.25) continue
        let kind = 'axis-tick'
        if (background) kind = /里程/.test(text) ? 'markline-label' : /^[ST]\d+/.test(text) ? 'scatter-label' : 'data-label'
        else if (/（米）/.test(text)) kind = 'axis-name'
        items.push({
          id: '',
          category: 'echarts-canvas',
          group: 'echarts',
          kind,
          text,
          selector: '.chart-host canvas',
          container: { selector: '.chart-host', rect: hostRect },
          box,
          glyphBox,
          clippedBox: clipped,
          visibleFraction: round(area(clipped) / Math.max(1, area(box)), 4),
          font: el.style?.font || '',
          fontSize: round(Number(el.style?.fontSize) || 0),
          fontWeight: el.style?.fontWeight ?? null,
          fill: el.style?.fill ?? null,
          background,
          backgroundRadius,
          objectId: /^[ST]\d+/.test(text) ? text.match(/^[ST]\d+/)[0] : null,
        })
      }
      const chartCanvasIds = [...chartHost.querySelectorAll('canvas')]
        .map((canvas) => canvas.__uicheckCanvasId)
        .filter(Boolean)
      const canvasTextOps = chartCanvasIds.flatMap((id) => (audit.frames[id] || []).filter((op) => op.type === 'text'))
      const pickAxis = (axis) => {
        const item = Array.isArray(axis) ? axis[0] : axis
        if (!item) return null
        return {
          type: item.type,
          min: item.min,
          max: item.max,
          name: item.name,
          nameLocation: item.nameLocation,
          nameGap: item.nameGap,
          nameRotate: item.nameRotate,
          nameFontSize: item.nameTextStyle?.fontSize ?? null,
          axisLabelShow: item.axisLabel?.show ?? null,
          axisLabelFontSize: item.axisLabel?.fontSize ?? null,
          axisLabelMargin: item.axisLabel?.margin ?? null,
        }
      }
      diagnostics.echarts = {
        optionAudit: {
          animation: option.animation ?? null,
          grid: option.grid,
          xAxis: pickAxis(option.xAxis),
          yAxis: pickAxis(option.yAxis),
          series: (option.series || []).map((series) => ({
            name: series.name,
            type: series.type,
            dataLength: series.data?.length ?? null,
            label: series.label
              ? {
                  show: series.label.show ?? null,
                  position: series.label.position ?? null,
                  fontSize: series.label.fontSize ?? null,
                  fontWeight: series.label.fontWeight ?? null,
                  formatter: typeof series.label.formatter === 'string' ? series.label.formatter : series.label.formatter ? '[function]' : null,
                }
              : null,
            markLine: series.markLine
              ? {
                  dataLength: series.markLine.data?.length ?? null,
                  label: series.markLine.label
                    ? {
                        show: series.markLine.label.show ?? null,
                        position: series.markLine.label.position ?? null,
                        fontSize: series.markLine.label.fontSize ?? null,
                        formatter: typeof series.markLine.label.formatter === 'string' ? series.markLine.label.formatter : series.markLine.label.formatter ? '[function]' : null,
                      }
                    : null,
                }
              : null,
          })),
        },
        zrenderTextCount: tspans,
        canvasTextOps: canvasTextOps.length,
        canvasSize: { width: instance.getWidth(), height: instance.getHeight() },
        hostRect,
      }
    } catch (error) {
      diagnostics.errors.push(`ECharts: ${error instanceof Error ? error.message : String(error)}`)
    }
  }

  // -----------------------------------------------------------------------
  // 2. OpenLayers canvas labels (custom 2D plan). Text ops come from the real
  //    fillText stream; feature/style metadata (if route probe worked) adds
  //    object ids, kinds and expected background presence.
  // -----------------------------------------------------------------------
  const planHost = document.querySelector('.plan-canvas')
  if (planHost && planHost.closest('.plan-map') && isRendered(planHost)) {
    try {
      const planMapRoot = planHost.closest('.plan-map')
      const planLabels = []
      const map = (window.__uicheckOlMaps || []).find((candidate) => candidate.getTargetElement()?.closest('.plan-canvas') === planHost)
      const featureLabels = []
      let resolution = null
      if (map) {
        const view = map.getView()
        resolution = view.getResolution()
        for (const [layerIndex, layer] of map.getLayers().getArray().entries()) {
          if (!layer.getVisible()) continue
          const source = layer.getSource?.()
          const styleFunction = layer.getStyleFunction?.()
          if (!source || !styleFunction) continue
          for (const feature of source.getFeatures()) {
            const geometry = feature.getGeometry?.()
            if (geometry?.getType?.() !== 'Point') continue
            const rawStyles = styleFunction(feature, resolution)
            const styleList = Array.isArray(rawStyles) ? rawStyles : [rawStyles]
            for (const style of styleList.filter(Boolean)) {
              const textStyle = style.getText?.()
              const text = cleanText(textStyle?.getText?.())
              if (!text) continue
              const pixel = map.getPixelFromCoordinate(geometry.getCoordinates())
              if (!pixel) continue
              featureLabels.push({
                layerIndex,
                layerZIndex: layer.getZIndex(),
                kind: feature.get('featureKind') || null,
                objectId: feature.get('objectId') || null,
                text,
                font: textStyle.getFont?.() || null,
                textAlign: textStyle.getTextAlign?.() || 'center',
                textBaseline: textStyle.getTextBaseline?.() || null,
                offsetX: textStyle.getOffsetX?.() || 0,
                offsetY: textStyle.getOffsetY?.() || 0,
                padding: textStyle.getPadding?.() || null,
                backgroundFill: textStyle.getBackgroundFill?.()?.getColor?.() || null,
                pixel: { x: pixel[0], y: pixel[1] },
              })
            }
          }
        }
      }
      const fontMetricsCache = new Map()
      const metricsFor = (font, text) => {
        const key = `${font}||${text}`
        if (!fontMetricsCache.has(key)) {
          const probe = document.createElement('canvas').getContext('2d')
          probe.font = font
          const m = probe.measureText(text)
          fontMetricsCache.set(key, {
            width: m.width,
            ascent: m.actualBoundingBoxAscent,
            descent: m.actualBoundingBoxDescent,
          })
        }
        return fontMetricsCache.get(key)
      }
      const glyphFromOp = (op) => {
        const m = op.metrics || metricsFor(op.font, op.text)
        const width = m.width
        const ascent = Number.isFinite(m.ascent) ? m.ascent : 8
        const descent = Number.isFinite(m.descent) ? m.descent : 3
        const align = op.align || 'center'
        const baseline = op.baseline || 'middle'
        let left = 0
        if (align === 'center') left = -width / 2
        else if (align === 'right' || align === 'end') left = -width
        const glyphHeight = ascent + descent
        let top = 0
        if (baseline === 'middle') top = -glyphHeight / 2
        else if (baseline === 'top' || baseline === 'hanging') top = 0
        else if (baseline === 'bottom' || baseline === 'ideographic') top = -glyphHeight
        else top = -ascent
        const [a, b, c, d, e, f] = op.transform
        const rect = op.canvasRect
        const points = [
          [left, top],
          [left + width, top],
          [left, top + glyphHeight],
          [left + width, top + glyphHeight],
        ].map(([x, y]) => {
          // fillText() receives an explicit (x, y) origin (usually shifted by
          // half the text width or by OL's padding); include it before
          // applying the canvas transform.
          const px = op.x + x
          const py = op.y + y
          return [a * px + c * py + e + rect.x, b * px + d * py + f + rect.y]
        })
        const xs = points.map((p) => p[0])
        const ys = points.map((p) => p[1])
        return makeRect(Math.min(...xs), Math.min(...ys), Math.max(...xs) - Math.min(...xs), Math.max(...ys) - Math.min(...ys))
      }
      const planCanvases = [...planHost.querySelectorAll('canvas')]
      let totalTextOps = 0
      let matchedCount = 0
      for (const canvas of planCanvases) {
        const id = canvas.__uicheckCanvasId
        if (!id) continue
        const ops = audit.frames[id] || []
        const usedFills = new Set()
        let opIndex = 0
        for (const op of ops) {
          opIndex += 1
          if (op.type !== 'text') continue
          const text = cleanText(op.text)
          if (!text) continue
          totalTextOps += 1
          const glyph = glyphFromOp(op)
          const cursor = ops.indexOf(op)
          const glyphCenterX = glyph.left + glyph.width / 2
          const glyphCenterY = glyph.top + glyph.height / 2
          // Match the closest feature label by text and expected anchored center.
          let feature = null
          let bestDistance = Infinity
          for (const candidate of featureLabels) {
            if (candidate.text !== text) continue
            const expectedCenterX = op.canvasRect.x + candidate.pixel.x + candidate.offsetX + (candidate.textAlign === 'right' ? -glyph.width / 2 : candidate.textAlign === 'left' ? glyph.width / 2 : 0)
            const expectedTop = op.canvasRect.y + candidate.pixel.y + candidate.offsetY
            const baseline = candidate.textBaseline || 'middle'
            const expectedCenterY = expectedTop + (baseline === 'top' ? glyph.height / 2 : baseline === 'bottom' ? -glyph.height / 2 : 0)
            const distance = Math.hypot(expectedCenterX - glyphCenterX, expectedCenterY - glyphCenterY)
            if (distance < bestDistance) {
              bestDistance = distance
              feature = candidate
            }
          }
          if (!feature || bestDistance > 18) feature = null
          // Pair the most recent unused filled box that contains the glyph. OL
          // paints a label's background immediately before its text.
          let background = null
          const wantsBackground = feature ? Boolean(feature.backgroundFill && feature.backgroundFill !== 'transparent') : true
          if (wantsBackground) {
            for (let j = cursor - 1; j >= Math.max(0, cursor - 24); j -= 1) {
              const prior = ops[j]
              if (!prior || (prior.type !== 'fill' && prior.type !== 'fillRect') || usedFills.has(j)) continue
              if (prior.w < glyph.width - 2 || prior.h < glyph.height - 2) continue
              if (prior.w > glyph.width + 120 || prior.h > glyph.height + 52) continue
              if (prior.fillStyle === 'rgba(0, 0, 0, 0)' || prior.fillStyle === 'transparent') continue
              if (
                glyphCenterX < prior.x - 1 ||
                glyphCenterX > prior.x + prior.w + 1 ||
                glyphCenterY < prior.y - 1 ||
                glyphCenterY > prior.y + prior.h + 1
              ) {
                continue
              }
              usedFills.add(j)
              background = { x: prior.x, y: prior.y, w: prior.w, h: prior.h, fill: prior.fillStyle }
              break
            }
          }
          let box = background ? makeRect(background.x, background.y, background.w, background.h) : glyph
          const canvasRect = fromDomRect(canvas.getBoundingClientRect())
          const clipBase = intersectRect(canvasRect, box)
          if (!clipBase) continue
          const planRootClip = clipAgainstAncestors(makeRect(planHost.getBoundingClientRect().left, planHost.getBoundingClientRect().top, planHost.getBoundingClientRect().width, planHost.getBoundingClientRect().height), planHost, { includeSelf: true })
          let clipped = clipAgainstAncestors(clipBase, canvas, { includeSelf: true })
          if (clipped && planRootClip) clipped = intersectRect(clipped, planRootClip)
          if (!clipped || area(clipped) <= 0.25) continue
          if (feature) matchedCount += 1
          const fontSizeMatch = String(op.font || '').match(/(\d+(?:\.\d+)?)px/)
          items.push({
            id: '',
            category: 'openlayers-canvas',
            group: 'stage',
            kind: feature?.kind || (background ? 'canvas-label' : 'canvas-text'),
            objectId: feature?.objectId || null,
            layerZIndex: feature?.layerZIndex ?? null,
            text,
            selector: '.plan-canvas canvas',
            container: { selector: '.plan-canvas', rect: canvasRect },
            box,
            glyphBox: glyph,
            clippedBox: clipped,
            visibleFraction: round(area(clipped) / Math.max(1, area(box)), 4),
            font: op.font || null,
            fontSize: fontSizeMatch ? Number(fontSizeMatch[1]) : null,
            fontWeight: /(?:^|\s)(?:bold|[6-9]00)(?:\s|$)/.test(op.font || '') ? 'bold' : 'normal',
            fill: op.fillStyle || null,
            background: background?.fill || feature?.backgroundFill || null,
            textAlign: op.align || feature?.textAlign || null,
            featureMatched: Boolean(feature),
            featureMatchDistance: feature ? round(bestDistance, 2) : null,
            padding: feature?.padding || null,
          })
        }
      }
      diagnostics.openlayers = {
        mapPresent: Boolean(map),
        resolution,
        featureLabelCount: featureLabels.length,
        extractedCount: items.filter((item) => item.category === 'openlayers-canvas').length,
        canvasTextOps: totalTextOps,
        matchedFeatureLabels: matchedCount,
      }
    } catch (error) {
      diagnostics.errors.push(`OpenLayers: ${error instanceof Error ? error.message : String(error)}`)
    }
  }

  // -----------------------------------------------------------------------
  // 3. HTML overlays in the stage card: 3D .mine-label buttons, scene chrome,
  //    2D map tools/legend/scale + selected <select> value, stage caption.
  // -----------------------------------------------------------------------
  const stage = document.querySelector('.stage-card')
  if (stage && isRendered(stage)) {
    const stageRect = fromDomRect(stage.getBoundingClientRect())
    const stageClip = clipAgainstAncestors(stageRect, stage, { includeSelf: true })
    let mineTotal = 0
    let mineVisible = 0
    for (const el of stage.querySelectorAll('.mine-label')) {
      mineTotal += 1
      if (!isRendered(el)) continue
      const text = cleanText(el.querySelector('.label-text')?.textContent || el.textContent)
      if (!text) continue
      const box = fromDomRect(el.getBoundingClientRect())
      const glyphEl = el.querySelector('.label-text')
      const glyphBox = glyphEl ? fromDomRect(glyphEl.getBoundingClientRect()) : box
      const labelClip = clipAgainstAncestors(box, el, { includeSelf: false })
      const clipped = labelClip && stageClip ? intersectRect(labelClip, stageClip) : labelClip
      if (!clipped || area(clipped) <= 0.25) continue
      mineVisible += 1
      const sceneRoot = el.closest('.mine-scene') || stage
      items.push({
        id: '',
        category: 'html-overlay-3d-label',
        group: 'stage',
        kind: 'mine-label',
        objectId: el.dataset.mineLabel || null,
        text,
        selector: `.mine-label[data-mine-label="${el.dataset.mineLabel || ''}"]`,
        container: { selector: shortSelector(sceneRoot), rect: fromDomRect(sceneRoot.getBoundingClientRect()) },
        box,
        glyphBox,
        clippedBox: clipped,
        visibleFraction: round(area(clipped) / Math.max(1, area(box)), 4),
        ...parentInfo(glyphEl || el),
      })
    }

    let stageTextRuns = 0
    let planTextRuns = 0
    let controlRuns = 0
    const walker = document.createTreeWalker(stage, NodeFilter.SHOW_TEXT)
    let node
    while ((node = walker.nextNode())) {
      const raw = node.nodeValue ?? ''
      if (!raw.trim()) continue
      const parent = node.parentElement
      if (!parent) continue
      if (parent.closest('.mine-label, svg, option, optgroup, select, script, style, noscript, template')) continue
      if (!isRendered(parent)) continue
      const range = document.createRange()
      range.selectNodeContents(node)
      const rects = [...range.getClientRects()].filter((r) => r.width >= 0.5 && r.height >= 0.5)
      range.detach?.()
      if (rects.length === 0) continue
      const left = Math.min(...rects.map((r) => r.left))
      const top = Math.min(...rects.map((r) => r.top))
      const right = Math.max(...rects.map((r) => r.right))
      const bottom = Math.max(...rects.map((r) => r.bottom))
      const box = makeRect(left, top, right - left, bottom - top)
      const clipped = clipAgainstAncestors(box, parent, { includeSelf: true })
      if (!clipped || area(clipped) <= 0.25) continue
      const inPlan = Boolean(parent.closest('.plan-map'))
      const owner = inPlan ? parent.closest('.plan-map') : stage
      const clippedFinal = stageClip ? intersectRect(clipped, stageClip) : clipped
      if (!clippedFinal || area(clippedFinal) <= 0.25) continue
      if (inPlan) planTextRuns += 1
      else stageTextRuns += 1
      items.push({
        id: '',
        category: inPlan ? 'html-overlay-2d' : 'html-overlay-stage',
        group: 'stage',
        kind: 'dom-text',
        text: cleanText(raw),
        selector: shortSelector(parent),
        container: { selector: shortSelector(owner), rect: fromDomRect(owner.getBoundingClientRect()) },
        box,
        glyphBox: box,
        clippedBox: clippedFinal,
        visibleFraction: round(area(clippedFinal) / Math.max(1, area(box)), 4),
        ...parentInfo(parent),
      })
    }
    // Selected <select> value is rendered text but sits in options, not a
    // regular visible text node. Count it once using the select box.
    for (const select of stage.querySelectorAll('select')) {
      if (!isRendered(select)) continue
      const selected = select.selectedOptions?.[0]
      const text = cleanText(selected?.textContent || '')
      if (!text) continue
      const box = fromDomRect(select.getBoundingClientRect())
      const clipped = clipAgainstAncestors(box, select, { includeSelf: true })
      const clippedFinal = clipped && stageClip ? intersectRect(clipped, stageClip) : clipped
      if (!clippedFinal || area(clippedFinal) <= 0.25) continue
      const inPlan = Boolean(select.closest('.plan-map'))
      const owner = inPlan ? select.closest('.plan-map') : stage
      controlRuns += 1
      if (inPlan) planTextRuns += 1
      else stageTextRuns += 1
      items.push({
        id: '',
        category: inPlan ? 'html-overlay-2d' : 'html-overlay-stage',
        group: 'stage',
        kind: 'select-value',
        text,
        selector: shortSelector(select),
        container: { selector: shortSelector(owner), rect: fromDomRect(owner.getBoundingClientRect()) },
        box,
        glyphBox: box,
        clippedBox: clippedFinal,
        visibleFraction: round(area(clippedFinal) / Math.max(1, area(box)), 4),
        ...parentInfo(select),
      })
    }
    diagnostics.overlay = { mineTotal, mineVisible, stageTextRuns, planTextRuns, controlRuns }
  }

  // -----------------------------------------------------------------------
  // 4. SVG <text> labels (none in the current application, but this path is
  //    exercised by the injection self-test).
  // -----------------------------------------------------------------------
  let svgCount = 0
  let svgVisible = 0
  for (const svgRoot of document.querySelectorAll('svg')) {
    const textEls = [...svgRoot.querySelectorAll('text')].filter((el) => !el.closest('text') || el.closest('text') === el)
    if (textEls.length === 0) continue
    if (!isRendered(svgRoot)) continue
    for (const textEl of textEls) {
      svgCount += 1
      if (!isRendered(textEl)) continue
      const text = cleanText(textEl.textContent)
      if (!text) continue
      const box = fromDomRect(textEl.getBoundingClientRect())
      if (box.width <= 0.5 || box.height <= 0.5) continue
      const clipped = clipAgainstAncestors(box, svgRoot, { includeSelf: true })
      if (!clipped || area(clipped) <= 0.25) continue
      svgVisible += 1
      const group = svgRoot.closest('.stage-card') ? 'stage' : svgRoot.closest('.chart-host') ? 'echarts' : 'other'
      const ownerRect = fromDomRect(svgRoot.getBoundingClientRect())
      items.push({
        id: '',
        category: 'svg-text',
        group,
        kind: 'svg-text',
        text,
        selector: `${shortSelector(svgRoot)} text`,
        container: { selector: shortSelector(svgRoot), rect: ownerRect },
        box,
        glyphBox: box,
        clippedBox: clipped,
        visibleFraction: round(area(clipped) / Math.max(1, area(box)), 4),
        ...parentInfo(textEl),
      })
    }
  }
  diagnostics.svg = { totalTextElements: svgCount, visibleTextElements: svgVisible }

  // Assign stable ids after extraction.
  const counters = {}
  for (const item of items) {
    counters[item.category] = (counters[item.category] || 0) + 1
    item.id = `${item.category}#${counters[item.category]}`
  }
  const byCategory = {}
  for (const item of items) byCategory[item.category] = (byCategory[item.category] || 0) + 1
  const stageRect = stage && isRendered(stage) ? fromDomRect(stage.getBoundingClientRect()) : null
  const planRect = planHost && isRendered(planHost) ? fromDomRect(planHost.getBoundingClientRect()) : null
  const chartRect = chartHost && isRendered(chartHost) ? fromDomRect(chartHost.getBoundingClientRect()) : null
  return {
    capturedAt: new Date().toISOString(),
    viewport: { width: window.innerWidth, height: window.innerHeight },
    document: { scrollWidth: document.documentElement.scrollWidth, scrollHeight: document.documentElement.scrollHeight },
    regions: { stage: stageRect, planCanvas: planRect, chartHost: chartRect },
    items,
    byCategory,
    total: items.length,
    diagnostics,
  }
}

const OVERLAP_TOLERANCE = 0.5
const OUT_OF_BOUNDS_TOLERANCE = 0.5

export function intersectBoxes(a, b) {
  const left = Math.max(a.left, b.left)
  const top = Math.max(a.top, b.top)
  const right = Math.min(a.right, b.right)
  const bottom = Math.min(a.bottom, b.bottom)
  if (right - left > OVERLAP_TOLERANCE && bottom - top > OVERLAP_TOLERANCE) {
    return {
      x: Number(left.toFixed(2)),
      y: Number(top.toFixed(2)),
      width: Number((right - left).toFixed(2)),
      height: Number((bottom - top).toFixed(2)),
      area: Number(((right - left) * (bottom - top)).toFixed(2)),
    }
  }
  return null
}

export function analyzeItems(items) {
  const outOfBounds = []
  const overlaps = []
  const nearMisses = []
  for (const item of items) {
    const owner = item.container?.rect
    if (!owner) continue
    const overflow = {
      left: Math.max(0, owner.left - item.box.left),
      right: Math.max(0, item.box.right - owner.right),
      top: Math.max(0, owner.top - item.box.top),
      bottom: Math.max(0, item.box.bottom - owner.bottom),
    }
    const maxOverflow = Math.max(overflow.left, overflow.right, overflow.top, overflow.bottom)
    if (maxOverflow > OUT_OF_BOUNDS_TOLERANCE) {
      const edges = Object.entries(overflow)
        .filter(([, value]) => value > OUT_OF_BOUNDS_TOLERANCE)
        .map(([edge]) => edge)
      outOfBounds.push({
        type: 'out-of-bounds',
        severity: maxOverflow >= 6 ? 'high' : maxOverflow >= 2 ? 'medium' : 'low',
        category: item.category,
        kind: item.kind,
        objectId: item.objectId || null,
        text: item.text,
        selector: item.selector,
        container: item.container.selector,
        box: item.box,
        containerRect: owner,
        overflow: {
          edges,
          left: Number(overflow.left.toFixed(2)),
          right: Number(overflow.right.toFixed(2)),
          top: Number(overflow.top.toFixed(2)),
          bottom: Number(overflow.bottom.toFixed(2)),
          maxPx: Number(maxOverflow.toFixed(2)),
        },
        visibleFraction: item.visibleFraction,
        id: item.id,
      })
    }
  }
  const groups = new Map()
  for (const item of items) {
    if (!item.clippedBox) continue
    const group = item.group || 'stage'
    if (!groups.has(group)) groups.set(group, [])
    groups.get(group).push(item)
  }
  for (const [group, groupItems] of groups.entries()) {
    for (let i = 0; i < groupItems.length; i += 1) {
      for (let j = i + 1; j < groupItems.length; j += 1) {
        const a = groupItems[i]
        const b = groupItems[j]
        const inter = intersectBoxes(a.clippedBox, b.clippedBox)
        if (!inter) {
          const dx = Math.max(a.clippedBox.left - b.clippedBox.right, b.clippedBox.left - a.clippedBox.right, 0)
          const dy = Math.max(a.clippedBox.top - b.clippedBox.bottom, b.clippedBox.top - a.clippedBox.bottom, 0)
          const gap = Math.hypot(dx, dy)
          if (gap > 0.5 && gap <= 6) {
            nearMisses.push({
              type: 'near-miss',
              group,
              gapPx: Number(gap.toFixed(2)),
              gapX: Number(dx.toFixed(2)),
              gapY: Number(dy.toFixed(2)),
              a: { id: a.id, category: a.category, kind: a.kind, objectId: a.objectId || null, text: a.text, selector: a.selector, box: a.clippedBox },
              b: { id: b.id, category: b.category, kind: b.kind, objectId: b.objectId || null, text: b.text, selector: b.selector, box: b.clippedBox },
            })
          }
          continue
        }
        const areaA = a.clippedBox.width * a.clippedBox.height
        const areaB = b.clippedBox.width * b.clippedBox.height
        const smallerArea = Math.max(1, Math.min(areaA, areaB))
        const fractionSmaller = inter.area / smallerArea
        const fractionA = inter.area / Math.max(1, areaA)
        const fractionB = inter.area / Math.max(1, areaB)
        let severity = 'low'
        if (fractionSmaller >= 0.3 || (inter.width >= 4 && inter.height >= 4 && fractionSmaller >= 0.18)) severity = 'high'
        else if (fractionSmaller >= 0.12 || (inter.width >= 2 && inter.height >= 2)) severity = 'medium'
        overlaps.push({
          type: 'overlap',
          severity,
          group,
          a: {
            id: a.id,
            category: a.category,
            kind: a.kind,
            objectId: a.objectId || null,
            text: a.text,
            selector: a.selector,
            box: a.clippedBox,
            fullBox: a.box,
          },
          b: {
            id: b.id,
            category: b.category,
            kind: b.kind,
            objectId: b.objectId || null,
            text: b.text,
            selector: b.selector,
            box: b.clippedBox,
            fullBox: b.box,
          },
          intersection: inter,
          fractionOfSmaller: Number(fractionSmaller.toFixed(3)),
          fractionOfA: Number(fractionA.toFixed(3)),
          fractionOfB: Number(fractionB.toFixed(3)),
        })
      }
    }
  }
  const severityRank = { high: 0, medium: 1, low: 2 }
  outOfBounds.sort((a, b) => severityRank[a.severity] - severityRank[b.severity] || b.overflow.maxPx - a.overflow.maxPx)
  overlaps.sort(
    (a, b) =>
      severityRank[a.severity] - severityRank[b.severity] ||
      b.fractionOfSmaller - a.fractionOfSmaller ||
      b.intersection.area - a.intersection.area,
  )
  nearMisses.sort((a, b) => a.gapPx - b.gapPx)
  return { outOfBounds, overlaps, nearMisses: nearMisses.slice(0, 20), findings: [...outOfBounds, ...overlaps] }
}

export function validateState(state, expected = {}) {
  const checks = []
  const add = (name, ok, actual, wanted, note = '') => checks.push({ name, ok: Boolean(ok), actual, expected: wanted, note })
  add('total>0', state.total > 0, state.total, '>0')
  if (state.diagnostics.echarts) {
    const e = state.diagnostics.echarts
    add('echarts zrender text == canvas fillText', e.zrenderTextCount === e.canvasTextOps, e.canvasTextOps, e.zrenderTextCount, '两条独立采集路径计数一致')
    add('echarts extracted == zrender text', state.byCategory['echarts-canvas'] === e.zrenderTextCount, state.byCategory['echarts-canvas'] ?? 0, e.zrenderTextCount)
  }
  if (state.diagnostics.openlayers) {
    const o = state.diagnostics.openlayers
    add('openlayers extracted == canvas text ops', o.extractedCount === o.canvasTextOps, o.extractedCount, o.canvasTextOps, '每条 fillText 都换算成标签框')
    add('openlayers feature labels matched', o.matchedFeatureLabels === o.extractedCount, o.matchedFeatureLabels, o.extractedCount, '可与 OL feature/style 元数据关联')
  }
  if (state.diagnostics.overlay) {
    const o = state.diagnostics.overlay
    add('mine labels visible == extracted', o.mineVisible === (state.byCategory['html-overlay-3d-label'] ?? 0), state.byCategory['html-overlay-3d-label'] ?? 0, o.mineVisible, `定义 ${o.mineTotal} 个，仅可见者入账`)
  }
  if (expected.total !== undefined) add('expected extra count', state.total === expected.total, state.total, expected.total)
  return { ok: checks.every((check) => check.ok), checks }
}
