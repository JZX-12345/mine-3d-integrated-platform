<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import Feature from 'ol/Feature.js'
import type { FeatureLike } from 'ol/Feature.js'
import OlMap from 'ol/Map.js'
import View from 'ol/View.js'
import { defaults as defaultControls } from 'ol/control.js'
import Point from 'ol/geom/Point.js'
import LineString from 'ol/geom/LineString.js'
import VectorLayer from 'ol/layer/Vector.js'
import Projection from 'ol/proj/Projection.js'
import VectorSource from 'ol/source/Vector.js'
import { Circle as CircleStyle, Fill, Icon, Stroke, Style, Text } from 'ol/style.js'
import 'ol/ol.css'
import {
  horizontalLength,
  isPoint3,
  niceStep,
  pointOnRouteAt,
  projectPointToRoute,
  validRoutePoints,
  type MineRoute,
  type Point3,
  type SceneData,
} from '../utils/scene'
import UiIcon from './UiIcon.vue'

const props = defineProps<{
  data: SceneData
  selectedId: string
  targets: string[]
  activeRoute: string
}>()

const emit = defineEmits<{
  (event: 'select', id: string): void
}>()

const PORTAL_ICON_SRC = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(
  [
    '<svg xmlns="http://www.w3.org/2000/svg" width="42" height="42" viewBox="0 0 42 42">',
    '<circle cx="21" cy="21" r="19" fill="#0b2231" stroke="#3ee0c5" stroke-width="1.5"/>',
    '<path d="M12 30V20c0-6.2 3.8-10 9-10s9 3.8 9 10v10h-5V20c0-3.1-1.2-5-4-5s-4 1.9-4 5v10z" fill="#4de8cf"/>',
    '<path d="M9.5 30.5h23" fill="none" stroke="#c5fff5" stroke-width="1.5" stroke-linecap="round"/>',
    '</svg>',
  ].join(''),
)}`

const mapHost = ref<HTMLDivElement | null>(null)
const pointerCoord = ref<[number, number] | null>(null)
const scaleBar = ref<{ pixels: number; label: string } | null>(null)
const visible = reactive({
  routes: true,
  sections: true,
  temps: true,
})

const layerItems = [
  { key: 'routes' as const, label: '巷道中线', color: '#43ddc7' },
  { key: 'sections' as const, label: '已测断面', color: '#c0e4eb' },
  { key: 'temps' as const, label: '测温点', color: '#ffbd69' },
]

interface QuickObjectItem {
  value: string
  label: string
}

interface QuickObjectGroup {
  label: string
  items: QuickObjectItem[]
}

const quickObjectGroups = computed<QuickObjectGroup[]>(() => {
  const data = props.data
  const groups: QuickObjectGroup[] = [
    { label: '入口', items: [{ value: 'portal', label: '地面入口' }] },
  ]
  if (data.routes.length > 0) {
    groups.push({
      label: '巷道',
      items: data.routes.map((route) => ({
        value: route.id,
        label: `${route.name}（${route.id}）`,
      })),
    })
  }
  if (data.sections.length > 0) {
    groups.push({
      label: '已测断面',
      items: data.sections.map((section) => ({
        value: section.id,
        label: `${section.id} · 里程 ${section.s.toFixed(1)} 米`,
      })),
    })
  }
  if (data.temps.length > 0) {
    groups.push({
      label: '测温点',
      items: data.temps.map((item) => ({
        value: item.id,
        label: `${item.id} · ${item.name} ${item.temp.toFixed(1)} °C`,
      })),
    })
  }
  return groups
})

const selectedValueIsKnown = computed(() => {
  return quickObjectGroups.value.some((group) =>
    group.items.some((item) => item.value === props.selectedId),
  )
})

let map: OlMap | null = null
let view: View | null = null
let resizeObserver: ResizeObserver | null = null

const gridSource = new VectorSource()
const routeSource = new VectorSource()
const sectionSource = new VectorSource()
const tempSource = new VectorSource()
const portalSource = new VectorSource()
const labelSource = new VectorSource()

const gridLayer = new VectorLayer({
  source: gridSource,
  style: styleFor,
  zIndex: 2,
  updateWhileAnimating: false,
  updateWhileInteracting: false,
})
const routeLayer = new VectorLayer({ source: routeSource, style: styleFor, zIndex: 20 })
const sectionLayer = new VectorLayer({ source: sectionSource, style: styleFor, zIndex: 30 })
const tempLayer = new VectorLayer({ source: tempSource, style: styleFor, zIndex: 40 })
const portalLayer = new VectorLayer({ source: portalSource, style: styleFor, zIndex: 50 })
const labelLayer = new VectorLayer({
  source: labelSource,
  style: styleFor,
  zIndex: 60,
  declutter: true,
  updateWhileAnimating: false,
  updateWhileInteracting: false,
})

const portalIcon = new Icon({
  src: PORTAL_ICON_SRC,
  width: 38,
  height: 38,
  anchor: [0.5, 0.5],
  crossOrigin: 'anonymous',
})

function isSelected(id: string): boolean {
  return Boolean(props.selectedId) && props.selectedId === id
}

function isTarget(id: string): boolean {
  return props.targets.includes(id)
}

function makeFeature(
  geometry: Point | LineString,
  kind: string,
  options: { objectId?: string; pickKind?: string; axis?: boolean; text?: string } = {},
): Feature {
  const feature = new Feature({ geometry })
  feature.set('featureKind', kind)
  if (options.objectId !== undefined) feature.set('objectId', options.objectId)
  if (options.pickKind !== undefined) feature.set('pickKind', options.pickKind)
  if (options.axis !== undefined) feature.set('axis', options.axis)
  if (options.text !== undefined) feature.set('labelText', options.text)
  return feature
}

function styleFor(feature: FeatureLike): Style | Style[] {
  const kind = feature.get('featureKind') as string | undefined
  const objectId = (feature.get('objectId') as string | undefined) ?? ''
  const selected = isSelected(objectId)
  const target = isTarget(objectId)
  const active = !props.activeRoute || objectId === props.activeRoute

  if (kind === 'grid-line') {
    const axis = Boolean(feature.get('axis'))
    return new Style({
      stroke: new Stroke({
        color: axis ? 'rgba(255, 255, 255, 0.16)' : 'rgba(255, 255, 255, 0.065)',
        width: axis ? 1.2 : 1,
        lineDash: axis ? [5, 7] : undefined,
      }),
    })
  }

  if (kind === 'grid-label') {
    const labelX = feature.get('labelOnX') as boolean | undefined
    return new Style({
      zIndex: 1,
      text: new Text({
        text: String(feature.get('labelText') ?? ''),
        font: '12px "Microsoft YaHei UI", "Microsoft YaHei", sans-serif',
        fill: new Fill({ color: 'rgba(255, 255, 255, 0.42)' }),
        textAlign: labelX ? 'center' : 'right',
        textBaseline: labelX ? 'top' : 'middle',
      }),
    })
  }

  if (kind === 'route-line') {
    const highlight = selected || target
    const stroke = new Stroke({
      color: selected ? '#72f7e1' : target ? '#f3f4f5' : active ? '#3ed7c2' : 'rgba(170, 177, 184, 0.58)',
      width: highlight ? 4.1 : active ? 3.2 : 2.2,
      lineCap: 'round',
      lineJoin: 'round',
    })
    const styles: Style[] = []
    if (highlight) {
      styles.push(
        new Style({
          stroke: new Stroke({
            color: selected ? 'rgba(62, 224, 197, 0.18)' : 'rgba(255, 255, 255, 0.14)',
            width: 14,
            lineCap: 'round',
            lineJoin: 'round',
          }),
        }),
      )
    }
    styles.push(new Style({ stroke }))
    if (target && !selected) {
      styles.push(
        new Style({
          stroke: new Stroke({
            color: 'rgba(255, 255, 255, 0.85)',
            width: 1.2,
            lineDash: [2, 8],
            lineCap: 'round',
          }),
        }),
      )
    }
    return styles
  }

  if (kind === 'route-label') {
    if (!visible.routes) return []
    return new Style({
      zIndex: selected ? 100 : target ? 90 : active ? 40 : 20,
      text: new Text({
        text: String(feature.get('labelText') ?? ''),
        font: '600 12px "Microsoft YaHei UI", "Microsoft YaHei", sans-serif',
        fill: new Fill({ color: selected || target ? '#f3f4f5' : '#c6cbd0' }),
        backgroundFill: new Fill({
          color: 'rgba(15, 17, 19, 0.94)',
        }),
        backgroundStroke: new Stroke({
          color: selected ? 'rgba(62, 224, 197, 0.6)' : target ? 'rgba(255, 255, 255, 0.58)' : 'rgba(255, 255, 255, 0.16)',
          width: 1,
        }),
        padding: [5, 8, 4, 8],
        offsetY: -16,
        textAlign: 'center',
      }),
    })
  }

  if (kind === 'chainage') {
    if (!visible.routes) return []
    return new Style({
      zIndex: 2,
      image: new CircleStyle({
        radius: 2.1,
        fill: new Fill({ color: '#0c0e10' }),
        stroke: new Stroke({ color: 'rgba(190, 196, 202, 0.7)', width: 1.2 }),
      }),
      text: new Text({
        text: String(feature.get('labelText') ?? ''),
        font: '12px "Microsoft YaHei UI", "Microsoft YaHei", sans-serif',
        fill: new Fill({ color: 'rgba(185, 190, 196, 0.82)' }),
        offsetY: 14,
        textAlign: 'center',
        textBaseline: 'top',
      }),
    })
  }

  if (kind === 'section-line') {
    const highlight = selected || target
    const styles: Style[] = []
      if (highlight) {
        styles.push(
          new Style({
            stroke: new Stroke({
              color: selected ? 'rgba(62, 224, 197, 0.2)' : 'rgba(255, 255, 255, 0.16)',
              width: 13,
            lineCap: 'round',
          }),
        }),
      )
    }
    styles.push(
      new Style({
        stroke: new Stroke({
          color: selected ? '#8bfbe7' : target ? '#f3f4f5' : active ? '#c0e4eb' : 'rgba(175, 183, 191, 0.54)',
          width: highlight ? 4 : 2.2,
          lineCap: 'round',
        }),
      }),
    )
    return styles
  }

  if (kind === 'section-label') {
    if (!visible.sections) return []
    return new Style({
      zIndex: selected ? 100 : target ? 90 : active ? 50 : 10,
      text: new Text({
        text: String(feature.get('labelText') ?? ''),
        font: '600 12px "Microsoft YaHei UI", "Microsoft YaHei", sans-serif',
        fill: new Fill({
          color: selected ? '#052a27' : target ? '#f3f4f5' : active ? '#e6e9ec' : '#aab0b6',
        }),
        backgroundFill: new Fill({
          color: selected ? '#62eed8' : 'rgba(15, 17, 19, 0.94)',
        }),
        backgroundStroke: new Stroke({
          color: target ? 'rgba(255, 255, 255, 0.66)' : selected ? 'transparent' : active ? 'rgba(255, 255, 255, 0.22)' : 'rgba(255, 255, 255, 0.1)',
          width: 1,
        }),
        padding: [3, 5, 2, 5],
        offsetY: -16,
        textAlign: 'center',
      }),
    })
  }

  if (kind === 'temp-point') {
    const abnormal = Boolean(feature.get('abnormal'))
    const styles: Style[] = []
    if (abnormal) {
      styles.push(
        new Style({
          image: new CircleStyle({
            radius: 10,
            fill: new Fill({ color: 'rgba(255, 189, 105, 0.14)' }),
            stroke: new Stroke({ color: 'rgba(255, 189, 105, 0.36)', width: 1 }),
          }),
        }),
      )
    }
    if (selected || target) {
      styles.push(
        new Style({
          image: new CircleStyle({
            radius: 12.5,
            fill: new Fill({ color: 'rgba(8, 24, 38, 0)' }),
            stroke: new Stroke({
              color: selected ? '#65f2da' : '#f3f4f5',
              width: 2,
              lineDash: selected ? undefined : [3, 3],
            }),
          }),
        }),
      )
    }
    styles.push(
      new Style({
        image: new CircleStyle({
          radius: abnormal ? 5 : 4,
          fill: new Fill({ color: abnormal ? '#ffbd69' : '#70b7e7' }),
          stroke: new Stroke({ color: '#071827', width: 1.5 }),
        }),
      }),
    )
    return styles
  }

  if (kind === 'temp-label') {
    if (!visible.temps) return []
    return new Style({
      zIndex: selected ? 100 : target ? 90 : Boolean(feature.get('abnormal')) ? 30 : 5,
      text: new Text({
        text: String(feature.get('labelText') ?? ''),
        font: '600 12px "Microsoft YaHei UI", "Microsoft YaHei", sans-serif',
        fill: new Fill({ color: Boolean(feature.get('abnormal')) ? '#ffd394' : '#a7cceb' }),
        backgroundFill: new Fill({
          color: 'rgba(15, 17, 19, 0.94)',
        }),
        backgroundStroke: new Stroke({
          color: selected ? 'rgba(101, 242, 218, 0.56)' : target ? 'rgba(255, 255, 255, 0.58)' : 'transparent',
          width: 1,
        }),
        padding: [2, 4, 1, 4],
        offsetY: -20,
        textAlign: 'center',
      }),
    })
  }

  if (kind === 'portal-ring') {
    if (!selected && !target) return new Style({})
    return new Style({
      image: new CircleStyle({
        radius: 23,
        fill: new Fill({ color: selected ? 'rgba(62, 224, 197, 0.08)' : 'rgba(255, 255, 255, 0.05)' }),
        stroke: new Stroke({
          color: selected ? '#62f2da' : '#f3f4f5',
          width: 1.8,
          lineDash: selected ? undefined : [4, 4],
        }),
      }),
    })
  }

  if (kind === 'portal-icon') {
    return new Style({
      image: portalIcon,
    })
  }

  if (kind === 'portal-label') {
    return new Style({
      zIndex: selected ? 100 : target ? 90 : 80,
      text: new Text({
        text: '地面入口',
        font: '600 12px "Microsoft YaHei UI", "Microsoft YaHei", sans-serif',
        fill: new Fill({ color: selected || target ? '#f3f4f5' : '#c6cbd0' }),
        backgroundFill: new Fill({ color: 'rgba(15, 17, 19, 0.94)' }),
        backgroundStroke: new Stroke({
          color: selected ? 'rgba(62, 224, 197, 0.6)' : target ? 'rgba(255, 255, 255, 0.58)' : 'rgba(255, 255, 255, 0.16)',
          width: 1,
        }),
        padding: [4, 7, 3, 7],
        offsetY: -32,
        textAlign: 'center',
      }),
    })
  }

  return new Style({})
}

function sceneExtent(): [number, number, number, number] {
  const data = props.data
  let minX = Number.POSITIVE_INFINITY
  let minY = Number.POSITIVE_INFINITY
  let maxX = Number.NEGATIVE_INFINITY
  let maxY = Number.NEGATIVE_INFINITY

  const include = (x: number, y: number) => {
    minX = Math.min(minX, x)
    minY = Math.min(minY, y)
    maxX = Math.max(maxX, x)
    maxY = Math.max(maxY, y)
  }

  if (isPoint3(data.portal)) include(data.portal[0], data.portal[1])
  for (const route of data.routes) {
    for (const point of validRoutePoints(route)) include(point[0], point[1])
  }
  for (const section of data.sections) {
    if (isPoint3(section.pos)) include(section.pos[0], section.pos[1])
  }
  for (const temp of data.temps) {
    if (isPoint3(temp.pos)) include(temp.pos[0], temp.pos[1])
  }

  if (!Number.isFinite(minX) || !Number.isFinite(minY)) return [-12, -12, 12, 12]
  if (maxX - minX < 4) {
    const center = (minX + maxX) / 2
    minX = center - 4
    maxX = center + 4
  }
  if (maxY - minY < 4) {
    const center = (minY + maxY) / 2
    minY = center - 4
    maxY = center + 4
  }
  const margin = Math.max(maxX - minX, maxY - minY) * 0.07
  return [minX - margin, minY - margin, maxX + margin, maxY + margin]
}

function buildGrid(extent: [number, number, number, number]) {
  const [minX, minY, maxX, maxY] = extent
  const step = niceStep(Math.max(maxX - minX, maxY - minY), 7)
  const startX = Math.floor(minX / step) * step
  const startY = Math.floor(minY / step) * step
  const countX = Math.ceil((maxX - startX) / step)
  const countY = Math.ceil((maxY - startY) / step)

  for (let index = 0; index <= countX; index += 1) {
    const x = startX + index * step
    gridSource.addFeature(
      makeFeature(new LineString([[x, minY], [x, maxY]]), 'grid-line', {
        axis: Math.abs(x) < 1e-8,
      }),
    )
    const label = makeFeature(new Point([x, minY - step * 0.2]), 'grid-label', {
      text: `${Number(x.toFixed(2))}`,
    })
    label.set('labelOnX', true)
    labelSource.addFeature(label)
  }

  for (let index = 0; index <= countY; index += 1) {
    const y = startY + index * step
    gridSource.addFeature(
      makeFeature(new LineString([[minX, y], [maxX, y]]), 'grid-line', {
        axis: Math.abs(y) < 1e-8,
      }),
    )
    const label = makeFeature(new Point([minX - step * 0.2, y]), 'grid-label', {
      text: `${Number(y.toFixed(2))}`,
    })
    label.set('labelOnX', false)
    labelSource.addFeature(label)
  }
}

function rebuildFeatures() {
  gridSource.clear()
  routeSource.clear()
  sectionSource.clear()
  tempSource.clear()
  portalSource.clear()
  labelSource.clear()

  const data = props.data
  const portal: Point3 = isPoint3(data.portal) ? data.portal : [0, 0, 0]
  portalSource.addFeature(
    makeFeature(new Point([portal[0], portal[1]]), 'portal-ring', {
      objectId: 'portal',
      pickKind: 'portal',
    }),
  )
  portalSource.addFeature(
    makeFeature(new Point([portal[0], portal[1]]), 'portal-icon', {
      objectId: 'portal',
      pickKind: 'portal',
    }),
  )
  labelSource.addFeature(
    makeFeature(new Point([portal[0], portal[1]]), 'portal-label', {
      objectId: 'portal',
      pickKind: 'portal',
    }),
  )

  const routeMap = new Map<string, MineRoute>()
  for (const route of data.routes) {
    routeMap.set(route.id, route)
    const points = validRoutePoints(route)
    if (points.length === 0) continue
    const lineCoordinates = points.length === 1
      ? [[points[0]![0], points[0]![1]], [points[0]![0], points[0]![1]]]
      : points.map((point) => [point[0], point[1]] as [number, number])
    routeSource.addFeature(
      makeFeature(new LineString(lineCoordinates), 'route-line', {
        objectId: route.id,
        pickKind: 'route',
      }),
    )

    const total = horizontalLength(route)
    const middle = pointOnRouteAt(route, total / 2)
    if (middle) {
      labelSource.addFeature(
        makeFeature(new Point([middle.x, middle.y]), 'route-label', {
          objectId: route.id,
          pickKind: 'route',
          text: `${route.name}  ${route.id}`,
        }),
      )
    }

    if (route.id === props.activeRoute && total > 0) {
      const chainageStep = niceStep(total, 4)
      for (let distance = chainageStep; distance < total - chainageStep * 0.2; distance += chainageStep) {
        const at = pointOnRouteAt(route, distance)
        if (!at) continue
        labelSource.addFeature(
          makeFeature(new Point([at.x, at.y]), 'chainage', {
            text: `${Number(distance.toFixed(1))}`,
          }),
        )
      }
    }
  }

  for (const section of data.sections) {
    if (!isPoint3(section.pos)) continue
    const route = routeMap.get(section.route)
    const projected = route ? projectPointToRoute(route, section.pos) : null
    const x = projected?.x ?? section.pos[0]
    const y = projected?.y ?? section.pos[1]
    const tangentX = projected?.tangentX ?? 0
    const tangentY = projected?.tangentY ?? 1
    const normalX = -tangentY
    const normalY = tangentX
    const half = Math.max(Math.abs(section.width) / 2, 2.3)
    const line = new LineString([
      [x - normalX * half, y - normalY * half],
      [x + normalX * half, y + normalY * half],
    ])
    sectionSource.addFeature(
      makeFeature(line, 'section-line', {
        objectId: section.id,
        pickKind: 'section',
      }),
    )
    labelSource.addFeature(
      makeFeature(new Point([x, y]), 'section-label', {
        objectId: section.id,
        pickKind: 'section',
        text: section.id,
      }),
    )
  }

  for (const temp of data.temps) {
    if (!isPoint3(temp.pos)) continue
    const point = makeFeature(new Point([temp.pos[0], temp.pos[1]]), 'temp-point', {
      objectId: temp.id,
      pickKind: 'temp',
    })
    point.set('abnormal', Boolean(temp.abnormal))
    tempSource.addFeature(point)

    const label = makeFeature(new Point([temp.pos[0], temp.pos[1]]), 'temp-label', {
      objectId: temp.id,
      pickKind: 'temp',
      text: temp.id,
    })
    label.set('abnormal', Boolean(temp.abnormal))
    labelSource.addFeature(label)
  }

  buildGrid(sceneExtent())
}

function fitToData(animate = true) {
  if (!view) return
  view.fit(sceneExtent(), {
    padding: [78, 66, 76, 68],
    duration: animate ? 320 : 0,
    maxZoom: 19,
  })
}

function formatScaleDistance(meters: number): string {
  if (meters >= 1000) {
    const kilometers = meters / 1000
    return `${Number(kilometers.toFixed(kilometers < 10 ? 1 : 0))} 千米`
  }
  return `${Number(meters.toFixed(meters < 1 ? 2 : 0))} 米`
}

function updateScaleBar() {
  if (!view) return
  const resolution = view.getResolution()
  if (!resolution || !Number.isFinite(resolution) || resolution <= 0) {
    scaleBar.value = null
    return
  }
  const targetPixels = 86
  const maxMeters = resolution * targetPixels
  const magnitude = 10 ** Math.floor(Math.log10(maxMeters))
  const normalized = maxMeters / magnitude
  const niceMultiplier = normalized >= 5 ? 5 : normalized >= 2 ? 2 : 1
  const meters = niceMultiplier * magnitude
  scaleBar.value = {
    pixels: Math.max(28, Math.round(meters / resolution)),
    label: formatScaleDistance(meters),
  }
}

function zoomBy(factor: number) {
  if (!view) return
  const current = view.getResolution() ?? 1
  const target = Math.min(view.getMaxResolution(), Math.max(view.getMinResolution(), current / factor))
  view.animate({ resolution: target, duration: 180 })
}

function toggleLayer(key: keyof typeof visible) {
  visible[key] = !visible[key]
}

function objectCenter(id: string): [number, number] | null {
  const data = props.data
  if (id === 'portal' && isPoint3(data.portal)) return [data.portal[0], data.portal[1]]
  const temp = data.temps.find((item) => item.id === id)
  if (temp && isPoint3(temp.pos)) return [temp.pos[0], temp.pos[1]]
  const section = data.sections.find((item) => item.id === id)
  if (section && isPoint3(section.pos)) {
    const route = data.routes.find((item) => item.id === section.route)
    const projected = route ? projectPointToRoute(route, section.pos) : null
    return projected ? [projected.x, projected.y] : [section.pos[0], section.pos[1]]
  }
  const route = data.routes.find((item) => item.id === id)
  if (route) {
    const at = pointOnRouteAt(route, horizontalLength(route) / 2)
    if (at) return [at.x, at.y]
  }
  return null
}

function locateFromSelect(event: Event) {
  const id = (event.target as HTMLSelectElement).value
  if (!id) return
  emit('select', id)
  if (!view || !map) return

  const route = props.data.routes.find((item) => item.id === id)
  if (route) {
    const points = validRoutePoints(route)
    if (points.length > 0) {
      let minX = Number.POSITIVE_INFINITY
      let minY = Number.POSITIVE_INFINITY
      let maxX = Number.NEGATIVE_INFINITY
      let maxY = Number.NEGATIVE_INFINITY
      for (const point of points) {
        minX = Math.min(minX, point[0])
        minY = Math.min(minY, point[1])
        maxX = Math.max(maxX, point[0])
        maxY = Math.max(maxY, point[1])
      }
      const margin = Math.max(maxX - minX, maxY - minY, 6) * 0.18
      view.fit([minX - margin, minY - margin, maxX + margin, maxY + margin], {
        padding: [74, 200, 78, 68],
        duration: 320,
        maxZoom: 19,
      })
    }
    return
  }

  const center = objectCenter(id)
  if (center) {
    const current = view.getResolution() ?? 0.25
    const desired = Math.min(current, 0.06)
    view.animate({ center, resolution: Math.max(view.getMinResolution(), desired), duration: 320 })
  }
}

function applyVisibility() {
  routeLayer.setVisible(visible.routes)
  sectionLayer.setVisible(visible.sections)
  tempLayer.setVisible(visible.temps)
  labelLayer.changed()
}

function refreshStyles() {
  routeLayer.changed()
  sectionLayer.changed()
  tempLayer.changed()
  portalLayer.changed()
}

let viewportLeaveHandler: (() => void) | null = null

onMounted(() => {
  if (!mapHost.value) return
  const localProjection = new Projection({
    code: 'MINE:LOCAL',
    units: 'm',
    extent: [-100000, -100000, 100000, 100000],
  })
  const localView = new View({
    projection: localProjection,
    center: [0, 0],
    resolution: 1,
    minResolution: 0.015,
    maxResolution: 60,
  })

  const localMap = new OlMap({
    target: mapHost.value,
    layers: [gridLayer, routeLayer, sectionLayer, tempLayer, portalLayer, labelLayer],
    view: localView,
    controls: defaultControls({ zoom: false, rotate: false, attribution: false }),
  })
  view = localView
  map = localMap
  localView.on('change:resolution', updateScaleBar)

  localMap.on('singleclick', (event) => {
    if (!map) return
    const hits = map.getFeaturesAtPixel(event.pixel, { hitTolerance: 7 })
    const priority: Record<string, number> = { section: 4, temp: 3, portal: 2, route: 1 }
    let bestId = ''
    let bestPriority = 0
    for (const hit of hits) {
      const pickKind = hit.get('pickKind') as string | undefined
      const objectId = hit.get('objectId') as string | undefined
      if (!pickKind || !objectId) continue
      const score = priority[pickKind] ?? 0
      if (score > bestPriority) {
        bestPriority = score
        bestId = objectId
      }
    }
    if (bestId) emit('select', bestId)
  })

  localMap.on('pointermove', (event) => {
    if (!map || !mapHost.value) return
    const hit = map.hasFeatureAtPixel(event.pixel, { hitTolerance: 7 }) && map.getFeaturesAtPixel(event.pixel, { hitTolerance: 7 }).some((item) => Boolean(item.get('pickKind')))
    mapHost.value.style.cursor = hit ? 'pointer' : 'grab'
    pointerCoord.value = [event.coordinate[0] ?? 0, event.coordinate[1] ?? 0]
  })

  viewportLeaveHandler = () => {
    pointerCoord.value = null
    if (mapHost.value) mapHost.value.style.cursor = 'grab'
  }
  localMap.getViewport()?.addEventListener('mouseleave', viewportLeaveHandler)

  resizeObserver = new ResizeObserver(() => {
    map?.updateSize()
  })
  resizeObserver.observe(mapHost.value)

  rebuildFeatures()
  applyVisibility()
  localMap.updateSize()
  updateScaleBar()
  void nextTick(() => fitToData(false))
})

watch(
  () => props.data,
  () => {
    rebuildFeatures()
    refreshStyles()
    void nextTick(() => {
      map?.updateSize()
      fitToData(false)
    })
  },
)

watch(
  () => props.activeRoute,
  () => {
    rebuildFeatures()
    refreshStyles()
  },
)

watch(
  () => [props.selectedId, props.targets.join('\u0001')],
  () => {
    refreshStyles()
    map?.render()
  },
)

watch(
  () => [visible.routes, visible.sections, visible.temps],
  () => applyVisibility(),
)

onBeforeUnmount(() => {
  resizeObserver?.disconnect()
  resizeObserver = null
  if (viewportLeaveHandler && map) {
    map.getViewport()?.removeEventListener('mouseleave', viewportLeaveHandler)
  }
  viewportLeaveHandler = null
  view?.un('change:resolution', updateScaleBar)
  if (map) {
    map.setTarget(undefined)
  }
  map = null
  view = null
})
</script>

<template>
  <section class="plan-map" aria-label="二维矿井局部平面图">
    <div ref="mapHost" class="plan-canvas" aria-label="可交互的局部平面图，点击对象可联动查看详情"></div>

    <div class="map-north" aria-hidden="true">
      <span>北</span>
      <UiIcon name="arrow" :size="21" class="north-arrow" />
    </div>

    <div class="map-tools" aria-label="平面图工具">
      <div class="tools-heading">图层</div>
      <button
        v-for="item in layerItems"
        :key="item.key"
        type="button"
        class="layer-toggle"
        :class="{ 'is-off': !visible[item.key] }"
        :aria-pressed="visible[item.key]"
        :title="`显示或隐藏${item.label}`"
        @click="toggleLayer(item.key)"
      >
        <span class="layer-color" :style="{ background: item.color }"></span>
        <span class="layer-name">{{ item.label }}</span>
        <span class="toggle-track" aria-hidden="true"><span></span></span>
      </button>
      <div class="tool-divider"></div>
      <div class="zoom-row">
        <button type="button" aria-label="放大平面图" title="放大" @click="zoomBy(1.45)">
          <UiIcon name="plus" :size="17" />
        </button>
        <button type="button" aria-label="缩小平面图" title="缩小" @click="zoomBy(1 / 1.45)">
          <UiIcon name="minus" :size="17" />
        </button>
        <button type="button" aria-label="复位到全部对象" title="复位视野" @click="fitToData(true)">
          <UiIcon name="fit" :size="16" />
        </button>
      </div>
      <div class="tool-divider"></div>
      <label class="quick-locate">
        <span class="quick-locate-heading">
          快速定位
        </span>
        <span class="quick-select-wrap">
          <select
            :value="selectedId"
            aria-label="在平面图中快速定位对象"
            title="选择一个对象并移动到图面中央"
            @change="locateFromSelect"
          >
            <option v-if="!selectedValueIsKnown" value="" disabled>选择对象</option>
            <optgroup v-for="group in quickObjectGroups" :key="group.label" :label="group.label">
              <option v-for="item in group.items" :key="item.value" :value="item.value">
                {{ item.label }}
              </option>
            </optgroup>
          </select>
          <UiIcon name="chevron" :size="13" class="quick-chevron" />
        </span>
      </label>
    </div>

    <div class="map-legend" aria-label="图例">
      <span class="legend-heading">图例</span>
      <span class="legend-item">
        <UiIcon name="arch" :size="14" class="legend-arch" />
        地面入口
      </span>
      <span v-if="visible.temps" class="legend-item">
        <i class="legend-dot is-abnormal" aria-hidden="true"></i>
        热异常
      </span>
      <span v-if="visible.temps" class="legend-item">
        <i class="legend-dot is-normal" aria-hidden="true"></i>
        正常测温点
      </span>
    </div>

    <div class="map-coordinate" aria-live="off">
      <template v-if="pointerCoord">
        东 {{ pointerCoord[0].toFixed(1) }} · 北 {{ pointerCoord[1].toFixed(1) }} 米
      </template>
      <template v-else>移动指针查看局部坐标</template>
    </div>

    <div v-if="scaleBar" class="map-scale" aria-label="平面图比例尺">
      <span class="scale-zero">0</span>
      <span class="scale-track" :style="{ width: `${scaleBar.pixels}px` }" aria-hidden="true"></span>
      <span class="scale-value">{{ scaleBar.label }}</span>
    </div>
  </section>
</template>

<style scoped>
.plan-map {
  position: relative;
  width: 100%;
  height: 100%;
  min-height: 0;
  overflow: hidden;
  background: #0b0d0f;
}

.plan-canvas {
  position: absolute;
  inset: 0;
  cursor: grab;
}

.plan-canvas:active {
  cursor: grabbing;
}

.map-north {
  position: absolute;
  top: 16px;
  left: 16px;
  z-index: 8;
  display: flex;
  width: 40px;
  height: 54px;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  color: var(--text-2);
  font-size: var(--font-xs);
  font-weight: 600;
  line-height: 1.2;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  background: rgba(15, 17, 19, 0.94);
  pointer-events: none;
}

.north-arrow {
  color: var(--text-2);
  transform: rotate(-90deg);
}

.map-tools {
  position: absolute;
  top: 16px;
  right: 16px;
  z-index: 9;
  width: 168px;
  padding: 10px;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  background: rgba(15, 17, 19, 0.94);
}

.tools-heading {
  padding: 0 4px 6px;
  color: var(--text-3);
  font-size: var(--font-xs);
  line-height: 1.4;
}

.layer-toggle {
  display: flex;
  width: 100%;
  min-height: 32px;
  align-items: center;
  gap: 8px;
  padding: 4px;
  border-radius: var(--radius-sm);
  color: var(--text-2);
  font-size: var(--font-sm);
  text-align: left;
  transition:
    background 0.16s ease,
    color 0.16s ease;
}

.layer-toggle:hover {
  background: var(--surface-soft);
  color: var(--text-1);
}

.layer-toggle.is-off {
  color: var(--text-3);
}

.layer-toggle.is-off .layer-color {
  opacity: 0.35;
}

.layer-color {
  width: 7px;
  height: 7px;
  flex: 0 0 auto;
  border-radius: 50%;
}

.layer-name {
  flex: 1;
  white-space: nowrap;
}

.toggle-track {
  position: relative;
  display: inline-flex;
  width: 26px;
  height: 14px;
  flex: 0 0 auto;
  align-items: center;
  padding: 2px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.16);
  transition: background 0.16s ease;
}

.toggle-track > span {
  width: 10px;
  height: 10px;
  border-radius: 50%;
  background: #9aa1a8;
  transition:
    transform 0.16s ease,
    background 0.16s ease;
}

.layer-toggle[aria-pressed='true'] .toggle-track {
  background: rgba(62, 224, 197, 0.3);
}

.layer-toggle[aria-pressed='true'] .toggle-track > span {
  background: var(--accent);
  transform: translateX(12px);
}

.tool-divider {
  height: 1px;
  margin: 8px 2px;
  background: var(--line);
}

.zoom-row {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 4px;
}

.zoom-row button {
  display: grid;
  height: 32px;
  place-items: center;
  border-radius: var(--radius-sm);
  color: var(--text-2);
  transition:
    color 0.16s ease,
    background 0.16s ease;
}

.zoom-row button:hover {
  background: var(--surface-soft);
  color: var(--text-1);
}

.quick-locate {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: 5px;
  padding: 0 2px 1px;
}

.quick-locate-heading {
  padding: 0 2px;
  color: var(--text-3);
  font-size: var(--font-xs);
  line-height: 1.4;
}

.quick-select-wrap {
  position: relative;
  display: block;
}

.quick-select-wrap select {
  display: block;
  width: 100%;
  height: 34px;
  padding: 0 26px 0 9px;
  overflow: hidden;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  outline: none;
  appearance: none;
  background: var(--bg-1);
  color: var(--text-2);
  font-size: var(--font-xs);
  line-height: 1.3;
  text-overflow: ellipsis;
  white-space: nowrap;
  cursor: pointer;
  transition: border-color 0.16s ease;
}

.quick-select-wrap select:hover {
  border-color: var(--line-strong);
}

.quick-select-wrap select:focus-visible {
  border-color: var(--accent-line);
  outline: 2px solid var(--accent-soft);
  outline-offset: 1px;
}

.quick-select-wrap select option,
.quick-select-wrap select optgroup {
  background: var(--surface-raised);
  color: var(--text-1);
}

.quick-chevron {
  position: absolute;
  top: 50%;
  right: 8px;
  color: var(--text-3);
  pointer-events: none;
  transform: translateY(-50%);
}

.map-legend {
  position: absolute;
  bottom: 16px;
  left: 16px;
  z-index: 8;
  display: flex;
  max-width: calc(100% - 210px);
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 12px;
  padding: 7px 10px;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  background: rgba(15, 17, 19, 0.94);
  color: var(--text-2);
  font-size: var(--font-xs);
  line-height: 1.4;
  pointer-events: none;
}

.legend-heading {
  color: var(--text-1);
  font-weight: 600;
}

.legend-item {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  white-space: nowrap;
}

.legend-arch {
  color: var(--text-2);
}

.legend-dot {
  display: inline-block;
  width: 6px;
  height: 6px;
  margin: 0 1px;
  border-radius: 50%;
}

.legend-dot.is-abnormal {
  background: var(--amber);
}

.legend-dot.is-normal {
  background: #70b7e7;
}

.map-coordinate {
  position: absolute;
  right: 16px;
  bottom: 50px;
  z-index: 8;
  padding: 5px 9px;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  background: rgba(15, 17, 19, 0.88);
  color: var(--text-2);
  font-size: var(--font-xs);
  font-variant-numeric: tabular-nums;
  line-height: 1.4;
  pointer-events: none;
  white-space: nowrap;
}

.map-scale {
  position: absolute;
  right: 16px;
  bottom: 16px;
  z-index: 8;
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 5px 9px;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  background: rgba(15, 17, 19, 0.94);
  color: var(--text-2);
  font-size: var(--font-xs);
  font-variant-numeric: tabular-nums;
  line-height: 1.3;
  pointer-events: none;
  white-space: nowrap;
}

.scale-track {
  display: inline-block;
  height: 6px;
  flex: 0 0 auto;
  border: 1px solid #b4bac0;
  background: repeating-linear-gradient(
    90deg,
    rgba(220, 225, 229, 0.88) 0,
    rgba(220, 225, 229, 0.88) 25%,
    transparent 25%,
    transparent 50%
  );
}

.scale-value {
  color: var(--text-2);
}
</style>
