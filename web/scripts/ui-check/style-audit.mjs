import fs from 'node:fs'
import path from 'node:path'

// Serialized into the page by page.evaluate(). All counts are computed from
// current computed styles; no source declaration is assumed.
export function styleAuditInPage() {
  const round = (value, digits = 2) => Number(Number(value).toFixed(digits))
  const cleanText = (value) => String(value ?? '').replace(/\s+/g, ' ').trim()
  const rectOf = (r) => ({
    x: round(r.left),
    y: round(r.top),
    width: round(r.width),
    height: round(r.height),
    right: round(r.right),
    bottom: round(r.bottom),
  })
  const segment = (el) => {
    if (el.id) return `#${CSS.escape(el.id)}`
    let out = el.tagName.toLowerCase()
    for (const attr of ['data-mine-label', 'data-uicheck-test']) {
      if (el.hasAttribute(attr)) out += `[${attr}="${String(el.getAttribute(attr)).replace(/"/g, '\\"')}"]`
    }
    const classes = [...el.classList].filter((name) => !name.startsWith('data-v-')).slice(0, 3)
    if (classes.length > 0) out += `.${classes.map((name) => CSS.escape(name)).join('.')}`
    return out
  }
  const selectorFor = (el, pseudo = '') => {
    if (el.id) return `#${CSS.escape(el.id)}${pseudo}`
    const parts = []
    let node = el
    let depth = 0
    while (node && node instanceof Element && node !== document.body && depth < 4) {
      if (node.id) {
        parts.unshift(`#${CSS.escape(node.id)}`)
        break
      }
      const seg = segment(node)
      // Generic wrappers are skipped only once we have a specific child.
      if (parts.length === 0 || !/^(div|span|section|article|aside|main|header|footer|ul|ol|li)$/.test(seg)) {
        parts.unshift(seg)
      }
      node = node.parentElement
      depth += 1
    }
    return `${parts.join(' > ')}${pseudo}`
  }
  const isRendered = (el) => {
    if (!(el instanceof Element)) return false
    if (el.closest('script, style, noscript, template')) return false
    if (typeof el.checkVisibility === 'function') {
      try {
        if (!el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) return false
      } catch {
        // fallback below
      }
    }
    for (let node = el; node && node instanceof Element; node = node.parentElement) {
      const cs = getComputedStyle(node)
      if (cs.display === 'none' || cs.visibility === 'hidden' || cs.visibility === 'collapse') return false
      if (Number(cs.opacity) === 0) return false
    }
    const r = el.getBoundingClientRect()
    return r.width >= 0.5 && r.height >= 0.5
  }
  const clipInfo = (box, el) => {
    let left = box.left
    let top = box.top
    let right = box.right
    let bottom = box.bottom
    for (let node = el.parentElement; node && node instanceof Element; node = node.parentElement) {
      if (node === document.body || node === document.documentElement) continue
      const cs = getComputedStyle(node)
      const r = node.getBoundingClientRect()
      if (cs.overflowX !== 'visible') {
        left = Math.max(left, r.left)
        right = Math.min(right, r.right)
      }
      if (cs.overflowY !== 'visible') {
        top = Math.max(top, r.top)
        bottom = Math.min(bottom, r.bottom)
      }
    }
    const area = Math.max(0, right - left) * Math.max(0, bottom - top)
    return {
      clipped: area < (box.right - box.left) * (box.bottom - box.top) - 0.5,
      visibleArea: round(area),
      fullyClipped: area <= 0.25,
    }
  }
  const parsePx = (value) => {
    const n = parseFloat(value)
    return Number.isFinite(n) ? n : 0
  }
  const parseColorAlpha = (value) => {
    const text = String(value || '').trim()
    if (!text || text === 'transparent') return 0
    if (text.startsWith('#')) {
      const hex = text.slice(1)
      if (hex.length === 3 || hex.length === 4) {
        const a = hex.length === 4 ? parseInt(hex[3] + hex[3], 16) / 255 : 1
        return a
      }
      if (hex.length === 6 || hex.length === 8) {
        return hex.length === 8 ? parseInt(hex.slice(6, 8), 16) / 255 : 1
      }
      return 1
    }
    const match = text.match(/rgba?\(([^)]+)\)/)
    if (!match) return 1
    const parts = match[1].split(/[\s,/]+/).filter(Boolean)
    if (parts.length >= 4) return Number(parts[3])
    return 1
  }
  const shadowInfo = (value) => {
    if (!value || value === 'none') return null
    // Split multiple shadow layers on commas outside parentheses.
    const layers = []
    let depth = 0
    let current = ''
    for (const ch of value) {
      if (ch === '(') depth += 1
      if (ch === ')') depth -= 1
      if (ch === ',' && depth === 0) {
        layers.push(current.trim())
        current = ''
      } else current += ch
    }
    if (current.trim()) layers.push(current.trim())
    const parsed = layers.map((layer) => {
      const numbers = [...layer.matchAll(/(-?\d+(?:\.\d+)?)px/g)].map((m) => Number(m[1]))
      const x = numbers[0] ?? 0
      const y = numbers[1] ?? 0
      const blur = numbers[2] ?? 0
      const spread = numbers[3] ?? 0
      return {
        layer,
        inset: /\binset\b/.test(layer),
        x,
        y,
        blur,
        spread,
        glowLike: Math.abs(x) <= 1 && Math.abs(y) <= 1 && (blur > 0 || spread > 0),
      }
    })
    return {
      layers: parsed,
      layerCount: parsed.length,
      glowLike: parsed.some((layer) => layer.glowLike),
      inset: parsed.every((layer) => layer.inset),
    }
  }

  // ---------------------------------------------------------------------
  // Visible text elements (DOM text runs, select values, input placeholders)
  // ---------------------------------------------------------------------
  const parentNodes = new Map()
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT)
  let node
  while ((node = walker.nextNode())) {
    const raw = node.nodeValue ?? ''
    if (!raw.trim()) continue
    const parent = node.parentElement
    if (!parent) continue
    if (parent.closest('script, style, noscript, template, option, optgroup, select, svg, .sr-only')) continue
    if (parent.closest('.mine-label')) {
      // .mine-label is DOM text too, and should be counted once via its button
      // container rather than via child text boxes.
    }
    if (!isRendered(parent)) continue
    if (!parentNodes.has(parent)) parentNodes.set(parent, [])
    parentNodes.get(parent).push(node)
  }
  const textItems = []
  for (const [parent, nodes] of parentNodes.entries()) {
    const range = document.createRange()
    let text = ''
    let left = Infinity
    let top = Infinity
    let right = -Infinity
    let bottom = -Infinity
    for (const textNode of nodes) {
      text += textNode.nodeValue
      range.selectNodeContents(textNode)
      const rects = [...range.getClientRects()].filter((r) => r.width >= 0.5 && r.height >= 0.5)
      for (const r of rects) {
        left = Math.min(left, r.left)
        top = Math.min(top, r.top)
        right = Math.max(right, r.right)
        bottom = Math.max(bottom, r.bottom)
      }
    }
    range.detach?.()
    const clean = cleanText(text)
    if (!clean || !Number.isFinite(left)) continue
    const cs = getComputedStyle(parent)
    const box = { left, top, right, bottom, width: right - left, height: bottom - top }
    const clip = clipInfo(box, parent)
    const inViewport = right > 0 && left < window.innerWidth && bottom > 0 && top < window.innerHeight
    textItems.push({
      selector: selectorFor(parent),
      tag: parent.tagName.toLowerCase(),
      text: clean,
      kind: 'dom-text',
      fontSize: round(parsePx(cs.fontSize), 2),
      fontWeight: cs.fontWeight,
      color: cs.color,
      lineHeight: cs.lineHeight,
      letterSpacing: cs.letterSpacing,
      rect: rectOf(box),
      inViewport,
      clippedByOverflow: clip.clipped,
      fullyClipped: clip.fullyClipped,
      visibleInViewport: inViewport && !clip.fullyClipped,
    })
  }
  // Controls render text from state rather than a visible text node.
  for (const select of document.querySelectorAll('select')) {
    if (!isRendered(select)) continue
    const selected = select.selectedOptions?.[0]
    const text = cleanText(selected?.textContent || '')
    if (!text) continue
    const cs = getComputedStyle(select)
    const r = select.getBoundingClientRect()
    const box = { left: r.left, top: r.top, right: r.right, bottom: r.bottom }
    const clip = clipInfo(box, select)
    textItems.push({
      selector: selectorFor(select),
      tag: 'select',
      text,
      kind: 'select-value',
      fontSize: round(parsePx(cs.fontSize), 2),
      fontWeight: cs.fontWeight,
      color: cs.color,
      lineHeight: cs.lineHeight,
      letterSpacing: cs.letterSpacing,
      rect: rectOf(r),
      inViewport: r.bottom > 0 && r.top < window.innerHeight && r.right > 0 && r.left < window.innerWidth,
      clippedByOverflow: clip.clipped,
      fullyClipped: clip.fullyClipped,
      visibleInViewport: r.bottom > 0 && r.top < window.innerHeight && r.right > 0 && r.left < window.innerWidth && !clip.fullyClipped,
    })
  }
  for (const control of document.querySelectorAll('input, textarea')) {
    if (!isRendered(control)) continue
    if (control.type === 'hidden') continue
    const value = cleanText(control.value || '')
    const placeholder = cleanText(control.placeholder || '')
    const text = value || placeholder
    if (!text) continue
    const cs = getComputedStyle(control)
    const pseudo = !value && placeholder ? '::placeholder' : ''
    const pseudoStyle = pseudo ? getComputedStyle(control, pseudo) : null
    const r = control.getBoundingClientRect()
    const box = { left: r.left, top: r.top, right: r.right, bottom: r.bottom }
    const clip = clipInfo(box, control)
    textItems.push({
      selector: selectorFor(control, pseudo),
      tag: control.tagName.toLowerCase(),
      text,
      kind: value ? 'input-value' : 'placeholder',
      fontSize: round(parsePx(cs.fontSize), 2),
      fontWeight: cs.fontWeight,
      color: pseudoStyle?.color || cs.color,
      lineHeight: cs.lineHeight,
      letterSpacing: cs.letterSpacing,
      rect: rectOf(r),
      inViewport: r.bottom > 0 && r.top < window.innerHeight && r.right > 0 && r.left < window.innerWidth,
      clippedByOverflow: clip.clipped,
      fullyClipped: clip.fullyClipped,
      visibleInViewport: r.bottom > 0 && r.top < window.innerHeight && r.right > 0 && r.left < window.innerWidth && !clip.fullyClipped,
    })
  }

  // ---------------------------------------------------------------------
  // Scripted/canvas font sizes (independent of DOM computed style).
  // ---------------------------------------------------------------------
  const scriptedFonts = []
  const audit = window.__uicheckCanvasAudit
  const canvasSeen = new Set()
  for (const canvas of document.querySelectorAll('canvas')) {
    if (!canvas.__uicheckCanvasId || canvasSeen.has(canvas.__uicheckCanvasId)) continue
    if (!isRendered(canvas)) continue
    const kind = canvas.closest('.chart-host') ? 'echarts-canvas' : canvas.closest('.plan-canvas') ? 'openlayers-canvas' : null
    if (!kind) continue
    const ops = audit?.frames?.[canvas.__uicheckCanvasId] || []
    const counts = new Map()
    for (const op of ops) {
      if (op.type !== 'text' && op.type !== 'strokeText') continue
      const match = String(op.font || '').match(/(\d+(?:\.\d+)?)px/)
      if (!match) continue
      const size = round(Number(match[1]), 2)
      counts.set(size, (counts.get(size) || 0) + 1)
    }
    canvasSeen.add(canvas.__uicheckCanvasId)
    for (const [fontSize, count] of counts.entries()) {
      scriptedFonts.push({
        source: kind,
        selector: kind === 'echarts-canvas' ? '.chart-host canvas' : '.plan-canvas canvas',
        fontSize,
        count,
      })
    }
  }
  for (const textEl of document.querySelectorAll('svg text')) {
    if (!isRendered(textEl)) continue
    const text = cleanText(textEl.textContent)
    if (!text) continue
    const cs = getComputedStyle(textEl)
    scriptedFonts.push({
      source: 'svg-text',
      selector: selectorFor(textEl),
      fontSize: round(parsePx(cs.fontSize), 2),
      count: 1,
      text,
    })
  }

  // ---------------------------------------------------------------------
  // Effects: gradients, shadows, glow, filters, backdrop-filter, animations.
  // Scans real computed styles including ::before/::after.
  // ---------------------------------------------------------------------
  const effects = {
    gradients: [],
    boxShadows: [],
    textShadows: [],
    filters: [],
    backdropFilters: [],
    animations: [],
    transitions: [],
  }
  const gradientPattern = /(?:repeating-)?(?:linear|radial|conic)-gradient\(/g
  let elementsScanned = 0
  const elements = [document.documentElement, ...document.querySelectorAll('body *')]
  for (const el of elements) {
    if (!(el instanceof Element)) continue
    if (el.closest('head, script, style, noscript, template')) continue
    elementsScanned += 1
    const rendered = isRendered(el)
    const visit = (pseudo) => {
      const cs = getComputedStyle(el, pseudo || undefined)
      if (pseudo) {
        const content = cs.content
        if (!content || content === 'none' || content === 'normal') return
      }
      const selector = selectorFor(el, pseudo)
      const inViewportRect = el.getBoundingClientRect()
      const visible = rendered && !(pseudo && cs.content === 'none')
      const bg = cs.backgroundImage
      if (bg && bg !== 'none') {
        const matches = bg.match(gradientPattern)
        if (matches) {
          effects.gradients.push({
            selector,
            type: matches.map((m) => m.replace('(', '')).join(' + '),
            layers: matches.length,
            value: bg,
            visible,
            inViewport: visible && inViewportRect.bottom > 0 && inViewportRect.top < window.innerHeight && inViewportRect.right > 0 && inViewportRect.left < window.innerWidth,
          })
        }
      }
      if (cs.boxShadow && cs.boxShadow !== 'none') {
        const info = shadowInfo(cs.boxShadow)
        if (info) {
          effects.boxShadows.push({
            selector,
            value: cs.boxShadow,
            visible,
            inViewport: visible && inViewportRect.bottom > 0 && inViewportRect.top < window.innerHeight && inViewportRect.right > 0 && inViewportRect.left < window.innerWidth,
            ...info,
          })
        }
      }
      if (cs.textShadow && cs.textShadow !== 'none') {
        effects.textShadows.push({ selector, value: cs.textShadow, visible })
      }
      if (cs.filter && cs.filter !== 'none') {
        effects.filters.push({ selector, value: cs.filter, visible, glowLike: /drop-shadow/.test(cs.filter) })
      }
      const backdrop = cs.backdropFilter || cs.getPropertyValue('-webkit-backdrop-filter')
      if (backdrop && backdrop !== 'none') {
        effects.backdropFilters.push({ selector, value: backdrop, visible })
      }
      if (cs.animationName && cs.animationName !== 'none') {
        effects.animations.push({
          selector,
          name: cs.animationName,
          duration: cs.animationDuration,
          delay: cs.animationDelay,
          timingFunction: cs.animationTimingFunction,
          iterationCount: cs.animationIterationCount,
          playState: cs.animationPlayState,
          visible,
        })
      }
      if (cs.transitionDuration && cs.transitionDuration !== '0s' && !/^(0s(, )?)+$/.test(cs.transitionDuration)) {
        effects.transitions.push({
          selector,
          property: cs.transitionProperty,
          duration: cs.transitionDuration,
          visible,
        })
      }
    }
    visit('')
    visit('::before')
    visit('::after')
  }
  for (const key of Object.keys(effects)) {
    effects[key].sort((a, b) => Number(b.visible) - Number(a.visible))
  }

  // ---------------------------------------------------------------------
  // Radii: rounded surfaces, concentric/nested radius relationships.
  // ---------------------------------------------------------------------
  const rounded = []
  for (const el of document.querySelectorAll('body *')) {
    if (!(el instanceof HTMLElement)) continue
    if (!isRendered(el)) continue
    const cs = getComputedStyle(el)
    const corners = [cs.borderTopLeftRadius, cs.borderTopRightRadius, cs.borderBottomRightRadius, cs.borderBottomLeftRadius]
    if (corners.every((value) => parsePx(value) === 0)) continue
    if (corners.some((value) => value.includes('%'))) continue
    const r = parsePx(cs.borderTopLeftRadius)
    if (!(r > 0)) continue
    const rect = el.getBoundingClientRect()
    const minSide = Math.min(rect.width, rect.height)
    if (minSide <= 0.5) continue
    if (r >= minSide / 2 - 0.5) continue // circles / pills are not nested radius candidates
    const area = rect.width * rect.height
    if (area < 40) continue
    const backgroundAlpha = parseColorAlpha(cs.backgroundColor)
    const hasGradient = cs.backgroundImage !== 'none'
    const hasBorder = ['Top', 'Right', 'Bottom', 'Left'].some((side) => parsePx(cs[`border${side}Width`]) > 0)
    const hasShadow = cs.boxShadow !== 'none'
    if (!(backgroundAlpha > 0.01 || hasGradient || hasBorder || hasShadow)) continue
    const uniform = corners.every((value) => Math.abs(parsePx(value) - r) <= 0.25)
    rounded.push({
      el,
      selector: selectorFor(el),
      tag: el.tagName.toLowerCase(),
      radius: round(r),
      uniform,
      corners: corners.map((value) => round(parsePx(value))),
      width: round(rect.width),
      height: round(rect.height),
      rect,
      area,
      background: cs.backgroundColor,
      borderWidth: parsePx(cs.borderLeftWidth),
      boxShadow: cs.boxShadow,
      interactive: ['BUTTON', 'A', 'INPUT', 'SELECT', 'TEXTAREA'].includes(el.tagName),
    })
  }
  const roundedByEl = new Map(rounded.map((item) => [item.el, item]))
  const pairs = []
  for (const inner of rounded) {
    let node = inner.el.parentElement
    let depth = 0
    let outer = null
    while (node && node !== document.body && depth < 6) {
      if (roundedByEl.has(node)) {
        outer = roundedByEl.get(node)
        break
      }
      node = node.parentElement
      depth += 1
    }
    if (!outer) continue
    const outerRect = outer.rect
    const gaps = {
      left: round(inner.rect.left - outerRect.left - outer.borderWidth),
      right: round(outerRect.right - outer.borderWidth - inner.rect.right),
      top: round(inner.rect.top - outerRect.top - outer.borderWidth),
      bottom: round(outerRect.bottom - outer.borderWidth - inner.rect.bottom),
    }
    const minGap = Math.min(gaps.left, gaps.right, gaps.top, gaps.bottom)
    if (minGap < 0) continue
    const expected = round(Math.max(0, outer.radius - minGap))
    const delta = round(inner.radius - expected)
    const areaRatio = inner.area / Math.max(1, outer.area)
    const widthRatio = inner.width / Math.max(1, outer.width)
    const cardLike = widthRatio >= 0.55 && inner.height >= 40 && areaRatio >= 0.08
    const controlLike = inner.interactive && minGap <= 8 && widthRatio < 0.85
    const kind = cardLike ? 'card' : controlLike ? 'control' : 'other'
    const flagged = (kind === 'card' && Math.abs(delta) > 1.5) || (kind === 'control' && Math.abs(delta) > 2.5)
    pairs.push({
      outer: outer.selector,
      inner: inner.selector,
      kind,
      depth,
      outerRadius: outer.radius,
      innerRadius: inner.radius,
      gaps,
      minGap,
      expectedRadius: expected,
      delta,
      widthRatio: round(widthRatio, 3),
      areaRatio: round(areaRatio, 3),
      flagged,
      severity: flagged ? (Math.abs(delta) >= 6 ? 'high' : 'medium') : 'ok',
    })
  }
  const radiusHistogram = {}
  for (const item of rounded) {
    const key = `${item.radius}px`
    radiusHistogram[key] = (radiusHistogram[key] || 0) + 1
  }

  // ---------------------------------------------------------------------
  // Copy duplication (exact repeats among visible text, len >= 4).
  // ---------------------------------------------------------------------
  const textByString = new Map()
  for (const item of textItems) {
    if (item.text.length < 4) continue
    if (!textByString.has(item.text)) textByString.set(item.text, [])
    textByString.get(item.text).push(item.selector)
  }
  const duplicateTexts = [...textByString.entries()]
    .filter(([, selectors]) => selectors.length > 1)
    .map(([text, selectors]) => ({ text, count: selectors.length, selectors: [...new Set(selectors)] }))
    .sort((a, b) => b.count - a.count || b.text.length - a.text.length)

  return {
    capturedAt: new Date().toISOString(),
    viewport: { width: window.innerWidth, height: window.innerHeight },
    document: {
      scrollWidth: document.documentElement.scrollWidth,
      scrollHeight: document.documentElement.scrollHeight,
      bodyScrollWidth: document.body.scrollWidth,
      bodyScrollHeight: document.body.scrollHeight,
    },
    counts: {
      visibleTextElements: textItems.length,
      domTextElements: textItems.filter((item) => item.kind === 'dom-text').length,
      controls: textItems.filter((item) => item.kind !== 'dom-text').length,
      textInViewport: textItems.filter((item) => item.visibleInViewport).length,
      clippedByOverflowText: textItems.filter((item) => item.clippedByOverflow).length,
      elementsScanned,
      roundedSurfaces: rounded.length,
      nestedRadiusPairs: pairs.length,
      flaggedRadiusPairs: pairs.filter((pair) => pair.flagged).length,
    },
    textItems,
    scriptedFonts,
    effects,
    radii: {
      surfaces: rounded.map(({ el, rect, area, ...rest }) => rest),
      pairs,
      radiusHistogram,
    },
    duplicateTexts,
  }
}

export async function collectStyleSnapshot(page) {
  return page.evaluate(styleAuditInPage)
}

export async function collectSectionTabSnapshot(page, { viewport, evidenceDir, label }) {
  await page.locator('#analysis-tab-section').click()
  await page.waitForFunction(() => {
    const audit = window.__uicheckCanvasAudit
    if (!audit) return false
    for (const [id, ops] of Object.entries(audit.frames || {})) {
      const canvas = audit.refs.get(id)
      if (!canvas?.closest('.chart-host')) continue
      if (ops.some((op) => op.type === 'text' && String(op.text).includes('横向偏移'))) return true
    }
    return false
  })
  await page.waitForTimeout(700)
  await page.screenshot({ path: path.join(evidenceDir, `${label}-${viewport.name}-section-tab.png`), fullPage: false })
  return collectStyleSnapshot(page)
}

function fontSizeSummary(snapshot) {
  const domMap = new Map()
  const selectors = new Map()
  for (const item of snapshot.textItems) {
    const key = item.fontSize
    domMap.set(key, (domMap.get(key) || 0) + 1)
    if (!selectors.has(key)) selectors.set(key, new Map())
    const selector = item.selector
    selectors.get(key).set(selector, (selectors.get(key).get(selector) || 0) + 1)
  }
  const dom = [...domMap.entries()]
    .map(([fontSize, count]) => ({
      fontSize,
      count,
      percent: Number(((count / Math.max(1, snapshot.textItems.length)) * 100).toFixed(1)),
      topSelectors: [...selectors.get(fontSize).entries()]
        .sort((a, b) => b[1] - a[1])
        .slice(0, 8)
        .map(([selector, n]) => ({ selector, count: n })),
    }))
    .sort((a, b) => b.count - a.count || a.fontSize - b.fontSize)
  const scriptedMap = new Map()
  for (const item of snapshot.scriptedFonts) {
    const key = item.fontSize
    if (!scriptedMap.has(key)) scriptedMap.set(key, { fontSize: key, count: 0, sources: {} })
    const row = scriptedMap.get(key)
    row.count += item.count
    row.sources[item.source] = (row.sources[item.source] || 0) + item.count
  }
  const scripted = [...scriptedMap.values()].sort((a, b) => b.count - a.count || a.fontSize - b.fontSize)
  const combinedMap = new Map()
  for (const row of dom) combinedMap.set(row.fontSize, (combinedMap.get(row.fontSize) || 0) + row.count)
  for (const row of scripted) combinedMap.set(row.fontSize, (combinedMap.get(row.fontSize) || 0) + row.count)
  const combined = [...combinedMap.entries()]
    .map(([fontSize, count]) => ({ fontSize, count }))
    .sort((a, b) => b.count - a.count || a.fontSize - b.fontSize)
  return { dom, scripted, combined }
}

function effectSummary(effects) {
  const byVisible = (list) => list.filter((item) => item.visible !== false)
  const gradientLayers = effects.gradients.reduce((sum, item) => sum + item.layers, 0)
  const visibleGradients = effects.gradients.filter((item) => item.visible !== false)
  const visibleShadows = byVisible(effects.boxShadows)
  return {
    gradients: {
      elements: effects.gradients.length,
      layers: gradientLayers,
      visibleElements: visibleGradients.length,
      visibleLayers: visibleGradients.reduce((sum, item) => sum + item.layers, 0),
      selectors: [...new Set(effects.gradients.map((item) => item.selector))],
    },
    boxShadows: {
      elements: effects.boxShadows.length,
      layers: effects.boxShadows.reduce((sum, item) => sum + item.layerCount, 0),
      glowLikeElements: effects.boxShadows.filter((item) => item.glowLike).length,
      visibleElements: visibleShadows.length,
      selectors: [...new Set(effects.boxShadows.map((item) => item.selector))],
    },
    textShadows: { elements: effects.textShadows.length, selectors: [...new Set(effects.textShadows.map((item) => item.selector))] },
    filters: { elements: effects.filters.length, selectors: [...new Set(effects.filters.map((item) => item.selector))] },
    backdropFilters: {
      elements: effects.backdropFilters.length,
      visibleElements: effects.backdropFilters.filter((item) => item.visible !== false).length,
      selectors: [...new Set(effects.backdropFilters.map((item) => item.selector))],
    },
    animations: {
      elements: effects.animations.length,
      visibleElements: effects.animations.filter((item) => item.visible !== false).length,
      names: [...new Set(effects.animations.map((item) => item.name))],
      selectors: [...new Set(effects.animations.map((item) => item.selector))],
    },
    transitions: {
      elements: effects.transitions.length,
      selectors: [...new Set(effects.transitions.map((item) => item.selector))].slice(0, 30),
    },
  }
}

function under12Summary(snapshot) {
  const dom = snapshot.textItems
    .filter((item) => item.fontSize < 12)
    .map((item) => ({
      selector: item.selector,
      text: item.text,
      fontSize: item.fontSize,
      color: item.color,
      rect: item.rect,
      inViewport: item.inViewport,
      clippedByOverflow: item.clippedByOverflow,
    }))
  const bySelector = new Map()
  for (const item of dom) {
    const key = `${item.fontSize}px | ${item.selector}`
    if (!bySelector.has(key)) bySelector.set(key, { fontSize: item.fontSize, selector: item.selector, count: 0, examples: [] })
    const row = bySelector.get(key)
    row.count += 1
    if (row.examples.length < 3) row.examples.push(item.text)
  }
  const scriptedMap = new Map()
  for (const item of snapshot.scriptedFonts) {
    if (item.fontSize >= 12) continue
    const key = `${item.source} | ${item.selector} | ${item.fontSize}px`
    if (!scriptedMap.has(key)) {
      scriptedMap.set(key, { source: item.source, selector: item.selector, fontSize: item.fontSize, count: 0 })
    }
    scriptedMap.get(key).count += item.count
  }
  return {
    dom,
    bySelector: [...bySelector.values()].sort((a, b) => b.count - a.count || a.fontSize - b.fontSize),
    scripted: [...scriptedMap.values()].sort((a, b) => b.count - a.count || a.fontSize - b.fontSize),
  }
}

export function buildStyleAuditReport({ label, baseURL, viewportResults, startedAt }) {
  const viewports = {}
  const overallUnder12 = new Map()
  const overallSizes = new Map()
  for (const [viewportName, viewportResult] of Object.entries(viewportResults)) {
    const states = viewportResult.styleStates || {}
    const processed = {}
    for (const [stateName, snapshot] of Object.entries(states)) {
      const fontSizes = fontSizeSummary(snapshot)
      const lessThan12 = under12Summary(snapshot)
      const effectsSummary = effectSummary(snapshot.effects)
      const flaggedRadii = snapshot.radii.pairs.filter((pair) => pair.flagged)
      const cardPairs = snapshot.radii.pairs.filter((pair) => pair.kind === 'card')
      const controlPairs = snapshot.radii.pairs.filter((pair) => pair.kind === 'control')
      processed[stateName] = {
        ...snapshot,
        analysis: {
          fontSizes,
          lessThan12,
          effectsSummary,
          radii: {
            histogram: snapshot.radii.radiusHistogram,
            flagged: flaggedRadii,
            cards: cardPairs,
            controls: controlPairs,
          },
        },
      }
      for (const row of fontSizes.combined) overallSizes.set(row.fontSize, (overallSizes.get(row.fontSize) || 0) + row.count)
      for (const row of lessThan12.bySelector) {
        const key = `${row.fontSize}px | ${row.selector}`
        if (!overallUnder12.has(key)) overallUnder12.set(key, { fontSize: row.fontSize, selector: row.selector, count: 0, states: [] })
        overallUnder12.get(key).count += row.count
        overallUnder12.get(key).states.push(`${viewportName}/${stateName}`)
      }
      for (const row of lessThan12.scripted) {
        const key = `${row.fontSize}px | ${row.source} | ${row.selector}`
        if (!overallUnder12.has(key)) overallUnder12.set(key, { fontSize: row.fontSize, selector: `${row.source} ${row.selector}`, count: 0, states: [] })
        overallUnder12.get(key).count += row.count
        overallUnder12.get(key).states.push(`${viewportName}/${stateName}`)
      }
    }
    viewports[viewportName] = {
      viewport: viewportResult.viewport,
      states: processed,
    }
  }
  const firstState = Object.values(viewports)[0]?.states?.default
  return {
    meta: {
      label,
      baseURL,
      startedAt,
      finishedAt: new Date().toISOString(),
      scope: '仅桌面工作台：1366×768、1440×900、1920×1080；按 DESIGN.md 不纳入手机端布局、横向溢出与触控目标审计。',
      definitions: {
        visibleTextElements: 'DOM 中已渲染且未 display:none/visibility:hidden/opacity:0/零尺寸 的文字元素（每个直接持有文本的元素计 1；另有 select 当前值与 input 占位符/值）。全页口径，不按当前视口/滚动位置剔除；同时给出 inViewport、clippedByOverflow 标记。',
        fontSize: 'getComputedStyle(el).fontSize，px，两位小数；scripted 为 ECharts/OpenLayers 画布与 SVG <text> 实际绘制字号。',
        roundedSurfaces: '可见、带背景/边框/阴影、圆角为 px 且不是 50% 胶囊/圆形的 HTML 表面。',
        nestedRadius: '对每个圆角表面，向上找最近的圆角表面作为外层；gaps 为相对外层边框盒的四边间距，expectedRadius=max(0, outerRadius-minGap)，delta=innerRadius-expectedRadius。card 类: 内层宽≥外层55%、高≥40、面积≥8%；control 类: 内层可交互、minGap≤8 且宽<外层85%。',
        effects: '扫描所有 HTML 元素及 ::before/::after 的真实 computed style；每个声明算 1 个使用点（多渐变层按层另计）。visible 表示当前状态该元素/伪元素已渲染。',
      },
      caveats: [
        '未安装 DESIGN.md，故不判定具体色值/字体品牌是否合规，仅报告计算后事实。',
        'ECharts 与 OpenLayers 的渐变、发光如果是 canvas 像素绘制而非 CSS，不在 computed style 统计内；文字位置由其独立测量脚本覆盖。',
        '全页可见文本包含滚出当前可视区的已渲染文本；视口内可见数量另由 counts.textInViewport 给出。',
      ],
    },
    summary: {
      overallCombinedFontSizes: [...overallSizes.entries()].map(([fontSize, count]) => ({ fontSize, count })).sort((a, b) => b.count - a.count || a.fontSize - b.fontSize),
      overallUnder12: [...overallUnder12.values()].sort((a, b) => b.count - a.count || a.fontSize - b.fontSize),
      viewportNames: Object.keys(viewports),
      firstStateDoc: firstState?.document || null,
    },
    viewports,
  }
}

export function styleAuditToText(report) {
  const lines = []
  lines.push(`# Computed style audit — ${report.meta.label}`)
  lines.push(`generated: ${report.meta.startedAt} → ${report.meta.finishedAt}`)
  lines.push(`baseURL: ${report.meta.baseURL}`)
  lines.push(`scope: ${report.meta.scope}`)
  lines.push('')
  lines.push('## Overall font-size distribution (DOM + scripted, all states)')
  for (const row of report.summary.overallCombinedFontSizes) lines.push(`  ${row.fontSize}px: ${row.count}`)
  lines.push('')
  lines.push('## <12px occurrences (aggregated across states)')
  if (report.summary.overallUnder12.length === 0) lines.push('  none')
  for (const row of report.summary.overallUnder12) {
    lines.push(`  ${row.fontSize}px x${row.count}  ${row.selector}  [${row.states.slice(0, 3).join(', ')}${row.states.length > 3 ? '…' : ''}]`)
  }
  lines.push('')
  for (const [viewportName, viewport] of Object.entries(report.viewports)) {
    lines.push(`## Viewport ${viewportName}`)
    for (const [stateName, state] of Object.entries(viewport.states)) {
      const a = state.analysis
      lines.push(`### ${stateName}`)
      lines.push(`  visibleTextElements=${state.counts.visibleTextElements} (dom=${state.counts.domTextElements}, controls=${state.counts.controls}, inViewport=${state.counts.textInViewport})`)
      lines.push(`  fontSizes DOM: ${a.fontSizes.dom.map((row) => `${row.fontSize}px×${row.count}`).join(', ')}`)
      lines.push(`  fontSizes scripted: ${a.fontSizes.scripted.map((row) => `${row.fontSize}px×${row.count}`).join(', ') || 'none'}`)
      lines.push(`  <12px DOM elements: ${a.lessThan12.dom.length}; scripted: ${a.lessThan12.scripted.reduce((sum, row) => sum + row.count, 0)}`)
      for (const row of a.lessThan12.bySelector.slice(0, 25)) {
        lines.push(`    ${row.fontSize}px ×${row.count} ${row.selector} e.g. ${row.examples.map((text) => `"${text.slice(0, 28)}"`).join(', ')}`)
      }
      for (const row of a.lessThan12.scripted) lines.push(`    [scripted] ${row.fontSize}px ×${row.count} ${row.source} ${row.selector}`)
      const e = a.effectsSummary
      lines.push(`  gradients: ${e.gradients.elements} elements / ${e.gradients.layers} layers; visible ${e.gradients.visibleElements}/${e.gradients.visibleLayers}`)
      lines.push(`  box-shadows: ${e.boxShadows.elements} elements / ${e.boxShadows.layers} layers; glow-like ${e.boxShadows.glowLikeElements}; visible ${e.boxShadows.visibleElements}`)
      lines.push(`  text-shadow: ${e.textShadows.elements}; filter: ${e.filters.elements}; backdrop-filter: ${e.backdropFilters.elements} (visible ${e.backdropFilters.visibleElements})`)
      lines.push(`  animations: ${e.animations.elements} (visible ${e.animations.visibleElements}) [${e.animations.names.join(', ') || 'none'}]`)
      lines.push(`  transitions: ${e.transitions.elements}; rounded surfaces: ${state.radii.surfaces.length}; flagged radius pairs: ${a.radii.flagged.length}`)
      for (const pair of a.radii.flagged) {
        lines.push(`    [radius:${pair.kind}] ${pair.outer} (r=${pair.outerRadius}) → ${pair.inner} (r=${pair.innerRadius}); gap=${pair.minGap}; expected=${pair.expectedRadius}; delta=${pair.delta}`)
      }
      if (state.duplicateTexts.length > 0) {
        lines.push(`  duplicate visible strings: ${state.duplicateTexts.slice(0, 10).map((d) => `"${d.text}"×${d.count}`).join(', ')}`)
      }
      lines.push('')
    }
  }
  return lines.join('\n') + '\n'
}
