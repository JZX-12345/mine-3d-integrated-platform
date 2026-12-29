<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import * as THREE from 'three'
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js'

const props = defineProps<{
  data: any
  targets: string[]
  view: string
}>()

const emit = defineEmits<{
  (event: 'select', id: string): void
}>()

type Vec3Tuple = [number, number, number]
type PointXZ = [number, number]
type ViewKey = 'panorama' | 'ground' | 'underground'
type FocusKind = 'targets' | 'view'

const UP = new THREE.Vector3(0, 1, 0)
const ROUTE_COLORS = ['#62e1dc', '#98b4ff', '#7bd8bd', '#f0c27e', '#b9a5ff', '#7ec8e8']
const ACTIVE_COLOR = 0xffc66e
const ACTIVE_CSS = '#ffc66e'
const TEMP_NORMAL_CSS = '#8ae9d6'
const TEMP_HOT_CSS = '#ffb06b'
const PANORAMA_DIR = new THREE.Vector3(0.64, 0.73, 0.21).normalize()
const GROUND_DIR = new THREE.Vector3(0.78, 0.52, 1.3).normalize()
const PORTAL_DIR = new THREE.Vector3(0.8, 0.43, 1.3).normalize()
const UNDERGROUND_DIR = new THREE.Vector3(0.78, 0.62, 0.32).normalize()
const TEMP_DIR = new THREE.Vector3(0.9, 0.55, 1.1).normalize()
const KEY_LIGHT_DIR = new THREE.Vector3(-0.45, 1.25, 0.85).normalize()
const FILL_LIGHT_DIR = new THREE.Vector3(1.05, 0.55, 0.72).normalize()

// 坐标约定：接口为米制 [东, 北, 高]；Three.js 中为 X 向东、Y 向上、-Z 向北。
function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value))
}

function asFiniteNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function asPoint3(value: unknown): Vec3Tuple | null {
  if (!Array.isArray(value) || value.length < 3) return null
  const x = asFiniteNumber(value[0])
  const y = asFiniteNumber(value[1])
  const z = asFiniteNumber(value[2])
  return x === null || y === null || z === null ? null : [x, y, z]
}

function toWorldPoint(value: unknown, origin: Vec3Tuple): THREE.Vector3 | null {
  const point = asPoint3(value)
  if (!point) return null
  return new THREE.Vector3(point[0] - origin[0], point[2] - origin[2], -(point[1] - origin[1]))
}

function fmtMetric(value: number | null | undefined, digits = 1): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—'
  return String(Number(value.toFixed(digits)))
}

function sanitizeTargets(input: unknown): string[] {
  if (!Array.isArray(input)) return []
  const seen = new Set<string>()
  const result: string[] = []
  for (const item of input) {
    const id = typeof item === 'string' ? item.trim() : ''
    if (id && !seen.has(id)) {
      seen.add(id)
      result.push(id)
    }
  }
  return result
}

function sameStringArray(a: string[], b: string[]): boolean {
  return a.length === b.length && a.every((item, index) => item === b[index])
}

function seededRandom(seed: number): () => number {
  let state = seed >>> 0
  return () => {
    state = (state + 0x6d2b79f5) >>> 0
    let t = state
    t = Math.imul(t ^ (t >>> 15), t | 1)
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61)
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}

interface NormalizedRoute {
  id: string
  name: string
  color: string
  worldPoints: THREE.Vector3[]
  planLength: number
  width: number
  height: number
}

interface NormalizedSection {
  id: string
  routeId: string
  s: number
  width: number
  height: number
  worldPos: THREE.Vector3 | null
}

interface NormalizedTemp {
  id: string
  name: string
  temp: number | null
  abnormal: boolean
  worldPos: THREE.Vector3 | null
}

interface NormalizedData {
  hasData: boolean
  demo: boolean
  epoch: string
  routes: NormalizedRoute[]
  sections: NormalizedSection[]
  temps: NormalizedTemp[]
}

function normalizeData(input: any): NormalizedData {
  const source = input && typeof input === 'object' ? input : null
  const rawPortal = source ? asPoint3(source.portal) : null
  const origin: Vec3Tuple = rawPortal ?? [0, 0, 0]

  const routes: NormalizedRoute[] = []
  const routeIds = new Set<string>()
  if (source && Array.isArray(source.routes)) {
    source.routes.forEach((item: any, index: number) => {
      if (!item || typeof item !== 'object') return
      const id = String(item.id ?? '').trim()
      if (!id || routeIds.has(id)) return
      const worldPoints: THREE.Vector3[] = []
      if (Array.isArray(item.points)) {
        for (const rawPoint of item.points) {
          const point = toWorldPoint(rawPoint, origin)
          if (point) worldPoints.push(point)
        }
      }
      let planLength = 0
      for (let i = 1; i < worldPoints.length; i += 1) {
        const previous = worldPoints[i - 1]
        const current = worldPoints[i]
        if (previous && current) planLength += Math.hypot(current.x - previous.x, current.z - previous.z)
      }
      const fallbackName = id === 'R1' ? '主巷' : id === 'R2' ? '支巷' : '巷道'
      const name = String(item.name ?? '').trim() || fallbackName
      routeIds.add(id)
      routes.push({
        id,
        name,
        color: ROUTE_COLORS[index % ROUTE_COLORS.length] ?? '#62e1dc',
        worldPoints,
        planLength,
        width: id === 'R1' ? 4.2 : 3.8,
        height: id === 'R1' ? 3.6 : 3.2,
      })
    })
  }

  const sections: NormalizedSection[] = []
  const sectionIds = new Set<string>()
  if (source && Array.isArray(source.sections)) {
    source.sections.forEach((item: any) => {
      if (!item || typeof item !== 'object') return
      const id = String(item.id ?? '').trim()
      if (!id || sectionIds.has(id)) return
      sectionIds.add(id)
      sections.push({
        id,
        routeId: String(item.route ?? '').trim(),
        s: asFiniteNumber(item.s) ?? 0,
        width: Math.max(0, asFiniteNumber(item.width) ?? 0),
        height: Math.max(0, asFiniteNumber(item.height) ?? 0),
        worldPos: toWorldPoint(item.pos, origin),
      })
    })
  }

  const temps: NormalizedTemp[] = []
  const tempIds = new Set<string>()
  if (source && Array.isArray(source.temps)) {
    source.temps.forEach((item: any) => {
      if (!item || typeof item !== 'object') return
      const id = String(item.id ?? '').trim()
      if (!id || tempIds.has(id)) return
      tempIds.add(id)
      temps.push({
        id,
        name: String(item.name ?? '').trim() || '测温点',
        temp: asFiniteNumber(item.temp),
        abnormal: Boolean(item.abnormal),
        worldPos: toWorldPoint(item.pos, origin),
      })
    })
  }

  // 为无实测断面的巷道，以及缺宽高的断面，补足仅用于构型的默认尺寸。
  for (const route of routes) {
    const routeSections = sections.filter((section) => section.routeId === route.id)
    const widths = routeSections.map((section) => section.width).filter((value) => value > 0)
    const heights = routeSections.map((section) => section.height).filter((value) => value > 0)
    if (widths.length > 0) route.width = Math.max(...widths)
    if (heights.length > 0) route.height = Math.max(...heights)
  }
  for (const section of sections) {
    const route = routes.find((item) => item.id === section.routeId)
    if (!(section.width > 0)) section.width = route?.width ?? 4.2
    if (!(section.height > 0)) section.height = route?.height ?? 3.6
  }

  const hasData =
    source !== null &&
    (routes.length > 0 || sections.length > 0 || temps.length > 0 || rawPortal !== null)
  return {
    hasData,
    demo: Boolean(source?.demo),
    epoch: typeof source?.epoch === 'string' ? source.epoch.trim() : '',
    routes,
    sections,
    temps,
  }
}

// ---------------------------------------------------------------------------
// 场景、相机与进度状态
// ---------------------------------------------------------------------------

const rootRef = ref<HTMLElement | null>(null)
const canvasRef = ref<HTMLCanvasElement | null>(null)
const compassNeedleRef = ref<HTMLElement | null>(null)
const webglError = ref('')
const isCompact = ref(false)
const isNarrow = ref(false)
const xrayMode = ref(false)
const localPicked = ref('')
const normalized = shallowRef<NormalizedData>(normalizeData(null))

const labelDefs = shallowRef<LabelDef[]>([])

const scene = new THREE.Scene()
const camera = new THREE.PerspectiveCamera(34, 1, 0.1, 6000)
camera.position.set(36, 25, 42)
const fitCamera = new THREE.PerspectiveCamera(34, 1, 0.1, 6000)

let renderer: THREE.WebGLRenderer | null = null
let controls: OrbitControls | null = null
let resizeObserver: ResizeObserver | null = null
let rafId = 0
let mounted = false
let sceneReady = false
let cameraInitialized = false
let hasValidSize = false
let hasUserNavigated = false
let labelsDirty = true
let xrayFocus = false
let pendingFocus: FocusKind | null = null
let pendingFocusAnimate = true
let focusQueued = false
let lastCameraRequest: FocusKind = 'view'

const stageSize = { width: 1, height: 1 }

let currentWorld: THREE.Group | null = null
let terrainGroup: THREE.Group | null = null
let undergroundGroup: THREE.Group | null = null
let thermalGroup: THREE.Group | null = null
let helpersGroup: THREE.Group | null = null
let portalRuntime: PortalRuntime | null = null
let routeRuntimes: RouteRuntime[] = []
let sectionRuntimes: SectionRuntime[] = []
let tempRuntimes: TempRuntime[] = []
let pickables: THREE.Object3D[] = []
let slabMaterials: SlabMaterialState[] = []
let slabMeshes: THREE.Mesh[] = []
let groundLid: THREE.Mesh | null = null
let undergroundBounds = new THREE.Box3()
let siteBox = new THREE.Box3(new THREE.Vector3(-24, -4, -28), new THREE.Vector3(24, 8, 20))
let siteRadius = 34
let keyLight: THREE.DirectionalLight | null = null
let fillLight: THREE.DirectionalLight | null = null
let hemiLight: THREE.HemisphereLight | null = null

const raycaster = new THREE.Raycaster()
const pointerNdc = new THREE.Vector2()
let pointerStart: { x: number; y: number; id: number; button: number } | null = null
const colorActive = new THREE.Color(ACTIVE_COLOR)
const colorHot = new THREE.Color(TEMP_HOT_CSS)
const colorCool = new THREE.Color(TEMP_NORMAL_CSS)

const reducedMotion =
  typeof window !== 'undefined' && typeof window.matchMedia === 'function'
    ? window.matchMedia('(prefers-reduced-motion: reduce)').matches
    : false

interface LabelDef {
  id: string
  kind: 'portal' | 'route' | 'section' | 'temp'
  text: string
  activeText: string
  anchor: THREE.Vector3
  color: string
  priority: number
}

interface ArchShapeParams {
  spring: number
  rise: number
}

interface ProfileNode {
  x: number
  y: number
}

interface RouteFrame {
  p: THREE.Vector3
  t: THREE.Vector3
  right: THREE.Vector3
  plan: number
}

interface RouteRuntime {
  id: string
  name: string
  colorHex: string
  frames: RouteFrame[]
  planLength: number
  halfW: number
  height: number
  outerMat: THREE.MeshStandardMaterial
  innerMat: THREE.MeshStandardMaterial
  ribMat: THREE.MeshStandardMaterial
  floorMat: THREE.MeshStandardMaterial
  highlightGroup: THREE.Group
  highlightMat: THREE.MeshBasicMaterial
  focusBox: THREE.Box3
  anchor: THREE.Vector3
}

interface SectionRuntime {
  id: string
  routeId: string
  sValue: number
  width: number
  height: number
  base: THREE.Vector3
  right: THREE.Vector3
  tangent: THREE.Vector3
  normal: THREE.Vector3
  focusDir: THREE.Vector3
  focusBox: THREE.Box3
  anchor: THREE.Vector3
  baseColor: THREE.Color
  lineMat: THREE.LineBasicMaterial
  glowMat: THREE.LineBasicMaterial
  glowLine: THREE.LineLoop
  glowTube: THREE.Mesh
  glowTubeMat: THREE.MeshBasicMaterial
  fillMat: THREE.MeshBasicMaterial
  halo: THREE.Sprite
  haloMat: THREE.SpriteMaterial
  haloBase: number
  active: boolean
}

interface TempRuntime {
  id: string
  name: string
  temp: number | null
  abnormal: boolean
  group: THREE.Group
  baseColor: THREE.Color
  coreMat: THREE.MeshStandardMaterial
  core: THREE.Mesh
  wireMat: THREE.LineBasicMaterial
  wire: THREE.LineSegments
  halo: THREE.Sprite
  haloMat: THREE.SpriteMaterial
  haloBase: number
  phase: number
  focusBox: THREE.Box3
  anchor: THREE.Vector3
  active: boolean
}

interface PortalSpec {
  doorW: number
  doorH: number
  halfW: number
  spring: number
  rise: number
  ring: number
  facadeW: number
  facadeH: number
  facadeD: number
  pilasterW: number
  totalW: number
  frontZ: number
  topY: number
  signW: number
  signH: number
  signCenterY: number
  focusBox: THREE.Box3
  groundFocusBox: THREE.Box3
  anchor: THREE.Vector3
}

interface PortalRuntime {
  spec: PortalSpec
  facadeMat: THREE.MeshStandardMaterial
  ringMat: THREE.MeshStandardMaterial
  highlightGroup: THREE.Group
  highlightMat: THREE.LineBasicMaterial
  halo: THREE.Sprite
  haloMat: THREE.SpriteMaterial
  haloBase: number
  occluder: THREE.Mesh
  focusBox: THREE.Box3
  focusDir: THREE.Vector3
  anchor: THREE.Vector3
  active: boolean
}

interface SlabMaterialState {
  material: THREE.MeshStandardMaterial
  glassOpacity: number
  solidOpacity: number
}

interface CutHoleSpec {
  polygon: PointXZ[]
  halo: number
  frames: RouteFrame[]
}

interface ParcelSpec {
  xMin: number
  xMax: number
  zMin: number
  zMax: number
  width: number
  depth: number
  thickness: number
  soilDepth: number
  radius: number
  cutHole: CutHoleSpec | null
}

interface CameraTween {
  fromPos: THREE.Vector3
  fromTarget: THREE.Vector3
  toPos: THREE.Vector3
  toTarget: THREE.Vector3
  start: number
  duration: number
}

let cameraTween: CameraTween | null = null

// ---------------------------------------------------------------------------
// DOM 计算属性
// ---------------------------------------------------------------------------

const viewMode = computed<ViewKey>(() => {
  if (props.view === '地面') return 'ground'
  if (props.view === '地下') return 'underground'
  return 'panorama'
})

const viewTitle = computed(() => {
  if (viewMode.value === 'ground') return '地面入口'
  if (viewMode.value === 'underground') return '地下巷道'
  return '全景总览'
})

const knownTargetIds = computed<Set<string>>(() => {
  const ids = new Set<string>(['portal'])
  const value = normalized.value
  for (const route of value.routes) ids.add(route.id)
  for (const section of value.sections) ids.add(section.id)
  for (const temp of value.temps) ids.add(temp.id)
  return ids
})

const effectiveTargets = computed<string[]>(() => {
  if (localPicked.value) return [localPicked.value]
  const known = knownTargetIds.value
  return sanitizeTargets(props.targets).filter((id) => known.has(id))
})

const routeLegend = computed(() =>
  normalized.value.routes.map((route) => ({ id: route.id, name: route.name, color: route.color })),
)

const counts = computed(() => ({
  routes: normalized.value.routes.length,
  sections: normalized.value.sections.length,
  temps: normalized.value.temps.length,
  abnormal: normalized.value.temps.filter((item) => item.abnormal).length,
}))

const epochText = computed(() => normalized.value.epoch || '未登记')

function targetVisibleInMode(id: string, mode: ViewKey): boolean {
  if (id === 'portal') return mode !== 'underground'
  const value = normalized.value
  if (value.sections.some((item) => item.id === id)) return mode !== 'ground'
  if (value.routes.some((item) => item.id === id)) return mode !== 'ground'
  if (value.temps.some((item) => item.id === id)) return true
  return false
}

const visibleTargetIds = computed(() =>
  effectiveTargets.value.filter((id) => targetVisibleInMode(id, viewMode.value)),
)

const selectionSummary = computed(() => {
  const ids = visibleTargetIds.value
  if (ids.length === 0) return ''
  const value = normalized.value
  const details = ids.map((id) => {
    if (id === 'portal') return '地面拱门 · 矿井入口'
    const route = value.routes.find((item) => item.id === id)
    if (route) return `${route.id} ${route.name} · 水平长约 ${fmtMetric(route.planLength, 1)} 米`
    const section = value.sections.find((item) => item.id === id)
    if (section) {
      return `${section.id} · 里程 ${fmtMetric(section.s, 1)} 米 · 净宽 ${fmtMetric(section.width, 1)} 米 · 净高 ${fmtMetric(section.height, 1)} 米`
    }
    const temp = value.temps.find((item) => item.id === id)
    if (temp) {
      const tempText = temp.temp === null ? '暂无温度' : `${fmtMetric(temp.temp, 1)}℃`
      return `${temp.id} ${temp.name} · ${tempText} · ${temp.abnormal ? '异常' : '正常'}`
    }
    return id
  })
  if (details.length <= 2) return details.join('　｜　')
  const preview = ids.slice(0, 6).join('、')
  return `已定位 ${ids.length} 个目标：${preview}${ids.length > 6 ? ' 等' : ''}`
})

function isTarget(id: string): boolean {
  return effectiveTargets.value.includes(id)
}

function displayLabelText(label: LabelDef): string {
  return isTarget(label.id) ? label.activeText : label.text
}

// ---------------------------------------------------------------------------
// 断面轮廓、巷道壳体与通用几何体
// ---------------------------------------------------------------------------

function archShapeParams(halfW: number, height: number): ArchShapeParams {
  const safeHalf = Math.max(0.3, halfW)
  const safeHeight = Math.max(0.6, height)
  if (safeHeight >= safeHalf * 1.02) {
    const rise = Math.min(safeHalf, safeHeight * 0.7)
    return { spring: Math.max(safeHeight - rise, safeHeight * 0.28), rise }
  }
  const spring = safeHeight * 0.56
  return { spring, rise: safeHeight - spring }
}

function archProfilePoints(halfW: number, height: number, arcSegments = 18): ProfileNode[] {
  const { spring, rise } = archShapeParams(halfW, height)
  const points: ProfileNode[] = [{ x: -halfW, y: 0 }]
  for (let i = 0; i <= arcSegments; i += 1) {
    const theta = Math.PI - (Math.PI * i) / arcSegments
    points.push({ x: halfW * Math.cos(theta), y: spring + rise * Math.sin(theta) })
  }
  points.push({ x: halfW, y: 0 })
  return points
}

function makeArchSurfaceGeometry(frames: RouteFrame[], profile: ProfileNode[]): THREE.BufferGeometry {
  const positions: number[] = []
  const indices: number[] = []
  const count = profile.length
  for (const frame of frames) {
    for (const node of profile) {
      positions.push(
        frame.p.x + frame.right.x * node.x,
        frame.p.y + node.y,
        frame.p.z + frame.right.z * node.x,
      )
    }
  }
  for (let i = 0; i < frames.length - 1; i += 1) {
    for (let j = 0; j < count; j += 1) {
      const next = (j + 1) % count
      const a = i * count + j
      const b = i * count + next
      const c = (i + 1) * count + next
      const d = (i + 1) * count + j
      indices.push(a, b, d, b, c, d)
    }
  }
  const geometry = new THREE.BufferGeometry()
  geometry.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3))
  geometry.setIndex(indices)
  geometry.computeVertexNormals()
  geometry.computeBoundingBox()
  geometry.computeBoundingSphere()
  return geometry
}

function makeAnnularCapGeometry(
  frame: RouteFrame,
  outer: ProfileNode[],
  inner: ProfileNode[],
): THREE.BufferGeometry {
  const positions: number[] = []
  const indices: number[] = []
  const count = Math.min(outer.length, inner.length)
  const pushVertex = (node: ProfileNode): number => {
    positions.push(
      frame.p.x + frame.right.x * node.x,
      frame.p.y + node.y,
      frame.p.z + frame.right.z * node.x,
    )
    return positions.length / 3 - 1
  }
  for (let i = 0; i < count - 1; i += 1) {
    const outerA = outer[i]
    const outerB = outer[i + 1]
    const innerA = inner[i]
    const innerB = inner[i + 1]
    if (!outerA || !outerB || !innerA || !innerB) continue
    const a = pushVertex(outerA)
    const b = pushVertex(outerB)
    const c = pushVertex(innerB)
    const d = pushVertex(innerA)
    indices.push(a, b, c, a, c, d)
  }
  const outerStart = outer[0]
  const outerEnd = outer[count - 1]
  const innerStart = inner[0]
  const innerEnd = inner[count - 1]
  if (outerStart && outerEnd && innerStart && innerEnd) {
    const a = pushVertex(outerEnd)
    const b = pushVertex(outerStart)
    const c = pushVertex(innerStart)
    const d = pushVertex(innerEnd)
    indices.push(a, b, c, a, c, d)
  }
  const geometry = new THREE.BufferGeometry()
  geometry.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3))
  geometry.setIndex(indices)
  geometry.computeVertexNormals()
  return geometry
}

function makeFloorGeometry(
  frames: RouteFrame[],
  halfW: number,
  depth: number,
): THREE.BufferGeometry {
  const positions: number[] = []
  const indices: number[] = []
  for (const frame of frames) {
    const lx = frame.p.x - frame.right.x * halfW
    const lz = frame.p.z - frame.right.z * halfW
    const rx = frame.p.x + frame.right.x * halfW
    const rz = frame.p.z + frame.right.z * halfW
    positions.push(
      lx, frame.p.y + 0.018, lz,
      rx, frame.p.y + 0.018, rz,
      rx, frame.p.y - depth, rz,
      lx, frame.p.y - depth, lz,
    )
  }
  for (let i = 0; i < frames.length - 1; i += 1) {
    const base = i * 4
    const next = base + 4
    indices.push(base, base + 1, next + 1, base, next + 1, next)
    indices.push(base + 1, base + 2, next + 2, base + 1, next + 2, next + 1)
    indices.push(base + 2, base + 3, next + 3, base + 2, next + 3, next + 2)
    indices.push(base + 3, base, next, base + 3, next, next + 3)
  }
  if (frames.length > 1) {
    const last = (frames.length - 1) * 4
    indices.push(0, 2, 1, 0, 3, 2)
    indices.push(last, last + 1, last + 2, last, last + 2, last + 3)
  }
  const geometry = new THREE.BufferGeometry()
  geometry.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3))
  geometry.setIndex(indices)
  geometry.computeVertexNormals()
  return geometry
}

function makeSmoothCurve(points: THREE.Vector3[]): THREE.Curve<THREE.Vector3> {
  if (points.length === 2) {
    const first = points[0]
    const second = points[1]
    if (first && second) return new THREE.LineCurve3(first, second)
  }
  return new THREE.CatmullRomCurve3(points, false, 'centripetal', 0.5)
}

function makeTubeGeometry(
  points: THREE.Vector3[],
  radius: number,
  tubularSegments: number,
  radialSegments = 6,
): THREE.TubeGeometry {
  return new THREE.TubeGeometry(makeSmoothCurve(points), tubularSegments, radius, radialSegments, false)
}

function frameYaw(right: THREE.Vector3): number {
  return Math.atan2(-right.z, right.x)
}

function sampleRoute(points: THREE.Vector3[]): RouteFrame[] {
  if (points.length < 2) return []
  let approxLength = 0
  for (let i = 1; i < points.length; i += 1) {
    const previous = points[i - 1]
    const current = points[i]
    if (previous && current) approxLength += previous.distanceTo(current)
  }
  let curve: THREE.Curve<THREE.Vector3>
  if (points.length === 2) {
    const first = points[0]
    const second = points[1]
    if (!first || !second) return []
    curve = new THREE.LineCurve3(first, second)
  } else {
    curve = new THREE.CatmullRomCurve3(points, false, 'centripetal', 0.5)
  }
  curve.arcLengthDivisions = clamp(Math.ceil(approxLength * 5), 240, 2400)
  const length = curve.getLength()
  if (!Number.isFinite(length) || length < 0.01) return []
  const divisions = clamp(Math.ceil(length / 0.8), 24, 280)
  const samples = curve.getSpacedPoints(divisions)
  const frames: RouteFrame[] = []
  let previous: THREE.Vector3 | null = null
  let plan = 0
  for (let i = 0; i < samples.length; i += 1) {
    const point = samples[i]
    if (!point) continue
    const tangent = curve.getTangentAt(i / divisions).clone()
    if (tangent.lengthSq() < 1e-8) tangent.set(0, 0, -1)
    tangent.normalize()
    const right = new THREE.Vector3().crossVectors(tangent, UP)
    if (right.lengthSq() < 1e-6) right.set(1, 0, 0)
    right.normalize()
    if (previous) plan += Math.hypot(point.x - previous.x, point.z - previous.z)
    frames.push({ p: point.clone(), t: tangent, right, plan })
    previous = point
  }
  return frames
}

function nearestFrameByPlan(frames: RouteFrame[], target: number): RouteFrame {
  let best = frames[0]!
  let bestDistance = Math.abs(best.plan - target)
  for (const frame of frames) {
    const distance = Math.abs(frame.plan - target)
    if (distance < bestDistance) {
      best = frame
      bestDistance = distance
    }
  }
  return best
}

function nearestFrameTo(frames: RouteFrame[], point: THREE.Vector3): RouteFrame {
  let best = frames[0]!
  let bestDistance = Infinity
  for (const frame of frames) {
    const distance = frame.p.distanceToSquared(point)
    if (distance < bestDistance) {
      best = frame
      bestDistance = distance
    }
  }
  return best
}

// ---------------------------------------------------------------------------
// 巷道：半透明拱形壳体、结构肋、轨道与照明
// ---------------------------------------------------------------------------

function buildRoutes(
  data: NormalizedData,
  parent: THREE.Group,
  glowTex: THREE.Texture,
): { routes: RouteRuntime[]; bounds: THREE.Box3 } {
  const routes: RouteRuntime[] = []
  const bounds = new THREE.Box3()

  for (const route of data.routes) {
    const frames = sampleRoute(route.worldPoints)
    if (frames.length < 2) continue
    const halfW = clamp(route.width / 2, 1.4, 4.5)
    const height = clamp(route.height, 2.2, 7.5)
    const wall = clamp(Math.min(halfW * 0.11, height * 0.085), 0.16, 0.34)
    const planLength = Math.max(frames[frames.length - 1]?.plan ?? 0.01, 0.01)
    const group = new THREE.Group()
    group.name = `巷道-${route.id}`
    parent.add(group)

    const color = new THREE.Color(route.color)
    const outerProfile = archProfilePoints(halfW, height, 18)
    const innerProfile = archProfilePoints(halfW - wall, height - wall, 18)

    const outerMat = new THREE.MeshStandardMaterial({
      color: color.clone().lerp(new THREE.Color(0x1d4058), 0.32),
      emissive: color.clone(),
      emissiveIntensity: 0.42,
      roughness: 0.25,
      metalness: 0.25,
      transparent: true,
      opacity: 0.36,
      depthWrite: false,
      side: THREE.DoubleSide,
    })
    const outerMesh = new THREE.Mesh(makeArchSurfaceGeometry(frames, outerProfile), outerMat)
    outerMesh.name = `巷道外壳-${route.id}`
    outerMesh.renderOrder = 3
    outerMesh.userData.pickId = route.id
    group.add(outerMesh)
    pickables.push(outerMesh)

    const innerMat = new THREE.MeshStandardMaterial({
      color: 0x0d2636,
      emissive: color.clone(),
      emissiveIntensity: 0.25,
      roughness: 0.65,
      metalness: 0.1,
      transparent: true,
      opacity: 0.24,
      depthWrite: false,
      side: THREE.DoubleSide,
    })
    const innerMesh = new THREE.Mesh(makeArchSurfaceGeometry(frames, innerProfile), innerMat)
    innerMesh.name = `巷道内壁-${route.id}`
    innerMesh.renderOrder = 2
    group.add(innerMesh)

    const capMat = new THREE.MeshStandardMaterial({
      color: 0xa9c0cb,
      emissive: color.clone().multiplyScalar(0.22),
      emissiveIntensity: 0.35,
      roughness: 0.68,
      metalness: 0.22,
      side: THREE.DoubleSide,
    })
    const startCap = new THREE.Mesh(
      makeAnnularCapGeometry(frames[0]!, outerProfile, innerProfile),
      capMat,
    )
    startCap.name = `巷道入口环-${route.id}`
    group.add(startCap)
    const lastFrame = frames[frames.length - 1]
    if (lastFrame) {
      const endCap = new THREE.Mesh(
        makeAnnularCapGeometry(lastFrame, outerProfile, innerProfile),
        capMat,
      )
      endCap.name = `巷道末端环-${route.id}`
      group.add(endCap)
    }

    const floorMat = new THREE.MeshStandardMaterial({
      color: 0x243846,
      emissive: 0x000000,
      emissiveIntensity: 0,
      roughness: 0.88,
      metalness: 0.16,
    })
    const floorMesh = new THREE.Mesh(makeFloorGeometry(frames, halfW, 0.24), floorMat)
    floorMesh.name = `巷道底板-${route.id}`
    floorMesh.receiveShadow = true
    floorMesh.userData.pickId = route.id
    group.add(floorMesh)
    pickables.push(floorMesh)

    const ribMat = new THREE.MeshStandardMaterial({
      color: 0x86aabe,
      emissive: color.clone(),
      emissiveIntensity: 0.34,
      roughness: 0.36,
      metalness: 0.68,
    })
    const ribProfile = archProfilePoints(halfW - wall - 0.04, height - wall - 0.04, 15)
    const ribStep = clamp(planLength / 13, 4.6, 7.2)
    const ribRadius = clamp(halfW * 0.024, 0.042, 0.082)
    for (let distance = 4.2; distance < planLength - 1.4; distance += ribStep) {
      const frame = nearestFrameByPlan(frames, distance)
      const ribPoints = ribProfile.map(
        (node) =>
          new THREE.Vector3(
            frame.p.x + frame.right.x * node.x,
            frame.p.y + node.y,
            frame.p.z + frame.right.z * node.x,
          ),
      )
      const rib = new THREE.Mesh(makeTubeGeometry(ribPoints, ribRadius, 36, 6), ribMat)
      rib.name = `工程肋-${route.id}`
      group.add(rib)
      const yaw = frameYaw(frame.right)
      for (const side of [-1, 1]) {
        const foot = new THREE.Mesh(new THREE.BoxGeometry(0.26, 0.12, 0.32), ribMat)
        foot.position.copy(frame.p)
        foot.position.x += frame.right.x * side * (halfW - wall - 0.07)
        foot.position.z += frame.right.z * side * (halfW - wall - 0.07)
        foot.position.y += 0.08
        foot.rotation.y = yaw
        group.add(foot)
      }
    }

    const railMat = new THREE.MeshStandardMaterial({
      color: 0xafc5d2,
      emissive: 0x14313f,
      emissiveIntensity: 0.45,
      roughness: 0.32,
      metalness: 0.72,
    })
    const gauge = clamp(halfW * 0.52, 0.68, 1.08)
    const railRadius = 0.046
    for (const side of [-1, 1]) {
      const railPoints = frames.map((frame) => {
        const point = frame.p.clone()
        point.x += frame.right.x * side * gauge
        point.z += frame.right.z * side * gauge
        point.y += 0.165
        return point
      })
      const rail = new THREE.Mesh(
        makeTubeGeometry(railPoints, railRadius, clamp(frames.length * 2, 40, 320), 5),
        railMat,
      )
      rail.name = `钢轨-${route.id}`
      group.add(rail)
    }

    const sleeperMat = new THREE.MeshStandardMaterial({
      color: 0x44545f,
      roughness: 0.9,
      metalness: 0.08,
    })
    const sleeperTransforms: Array<{ frame: RouteFrame; yaw: number }> = []
    let walked = 0
    let nextSleeper = 0.5
    const sleeperStep = 1.36
    for (let i = 1; i < frames.length - 1; i += 1) {
      const previous = frames[i - 1]
      const current = frames[i]
      if (!previous || !current) continue
      walked += previous.p.distanceTo(current.p)
      if (walked >= nextSleeper) {
        sleeperTransforms.push({ frame: current, yaw: frameYaw(current.right) })
        nextSleeper += sleeperStep
      }
    }
    if (sleeperTransforms.length > 0) {
      const sleepers = new THREE.InstancedMesh(
        new THREE.BoxGeometry(1, 1, 1),
        sleeperMat,
        sleeperTransforms.length,
      )
      const matrix = new THREE.Matrix4()
      const quaternion = new THREE.Quaternion()
      const scale = new THREE.Vector3(gauge + 0.64, 0.075, 0.16)
      const position = new THREE.Vector3()
      sleeperTransforms.forEach(({ frame, yaw }, index) => {
        quaternion.setFromEuler(new THREE.Euler(0, yaw, 0))
        position.copy(frame.p)
        position.y += 0.08
        matrix.compose(position, quaternion, scale)
        sleepers.setMatrixAt(index, matrix)
      })
      sleepers.instanceMatrix.needsUpdate = true
      sleepers.name = `轨枕-${route.id}`
      group.add(sleepers)
    }

    const lampMat = new THREE.MeshStandardMaterial({
      color: 0xffefd0,
      emissive: 0xffbe68,
      emissiveIntensity: 2.8,
      roughness: 0.45,
      metalness: 0,
    })
    const lampGlowMat = new THREE.SpriteMaterial({
      map: glowTex,
      color: 0xffc77b,
      transparent: true,
      opacity: 0.8,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
    })
    const lampHousing = new THREE.BoxGeometry(0.46, 0.065, 0.2)
    const lampStep = 8.6
    let lampIndex = 0
    for (let distance = 5.4; distance < planLength - 1; distance += lampStep) {
      const frame = nearestFrameByPlan(frames, distance)
      const yaw = frameYaw(frame.right)
      const lamp = new THREE.Mesh(lampHousing, lampMat)
      lamp.position.copy(frame.p)
      lamp.position.y += height - wall - 0.17
      lamp.rotation.y = yaw
      lamp.name = `巷道灯具-${route.id}`
      group.add(lamp)
      const glow = new THREE.Sprite(lampGlowMat)
      glow.position.copy(lamp.position)
      glow.position.y -= 0.03
      glow.scale.setScalar(1.75)
      group.add(glow)
      if (lampIndex % 3 === 0) {
        const light = new THREE.PointLight(0xffc478, 15, 11, 1.8)
        light.position.copy(lamp.position)
        light.position.y -= 0.28
        group.add(light)
      }
      lampIndex += 1
    }

    const edgeColor = color.clone().lerp(new THREE.Color(0xffffff), 0.28)
    const edgeMat = new THREE.LineBasicMaterial({
      color: edgeColor,
      transparent: true,
      opacity: 0.46,
      depthWrite: false,
    })
    const ridgePoints = frames.map((frame) => frame.p.clone().addScaledVector(UP, height + 0.025))
    const ridge = new THREE.Line(new THREE.BufferGeometry().setFromPoints(ridgePoints), edgeMat)
    ridge.name = `巷道轮廓线-${route.id}`
    group.add(ridge)
    for (const side of [-1, 1]) {
      const skirtPoints = frames.map((frame) => {
        const point = frame.p.clone().addScaledVector(UP, 0.11)
        point.x += frame.right.x * side * (halfW - wall - 0.015)
        point.z += frame.right.z * side * (halfW - wall - 0.015)
        return point
      })
      const skirt = new THREE.Line(new THREE.BufferGeometry().setFromPoints(skirtPoints), edgeMat)
      skirt.name = `巷道边线-${route.id}`
      group.add(skirt)
    }

    const highlightGroup = new THREE.Group()
    highlightGroup.name = `巷道高亮-${route.id}`
    const highlightMat = new THREE.MeshBasicMaterial({
      color: ACTIVE_COLOR,
      transparent: true,
      opacity: 0.86,
      depthWrite: false,
      blending: THREE.AdditiveBlending,
      toneMapped: false,
    })
    const highlightPoints = frames.map((frame) => {
      const point = frame.p.clone().addScaledVector(UP, height + 0.22)
      return point
    })
    const highlightMesh = new THREE.Mesh(
      makeTubeGeometry(highlightPoints, clamp(halfW * 0.038, 0.07, 0.11), clamp(frames.length * 2, 48, 240), 6),
      highlightMat,
    )
    highlightMesh.renderOrder = 9
    highlightGroup.add(highlightMesh)
    highlightGroup.visible = false
    group.add(highlightGroup)

    const focusBox = new THREE.Box3()
    for (const frame of frames) {
      for (const side of [-1, 1]) {
        focusBox.expandByPoint(
          new THREE.Vector3(
            frame.p.x + frame.right.x * side * halfW,
            frame.p.y + height + 0.25,
            frame.p.z + frame.right.z * side * halfW,
          ),
        )
        focusBox.expandByPoint(
          new THREE.Vector3(
            frame.p.x + frame.right.x * side * halfW,
            frame.p.y - 0.35,
            frame.p.z + frame.right.z * side * halfW,
          ),
        )
      }
    }
    focusBox.expandByScalar(0.35)
    const anchorFrame = nearestFrameByPlan(frames, planLength * 0.52)
    const anchor = anchorFrame.p.clone().addScaledVector(UP, height + 0.62)

    routes.push({
      id: route.id,
      name: route.name,
      colorHex: route.color,
      frames,
      planLength,
      halfW,
      height,
      outerMat,
      innerMat,
      ribMat,
      floorMat,
      highlightGroup,
      highlightMat,
      focusBox,
      anchor,
    })
    bounds.union(focusBox)
  }
  return { routes, bounds }
}

// ---------------------------------------------------------------------------
// 可点断面
// ---------------------------------------------------------------------------

function buildSections(
  data: NormalizedData,
  parent: THREE.Group,
  glowTex: THREE.Texture,
): THREE.Box3 {
  const out: SectionRuntime[] = []
  const bounds = new THREE.Box3()
  for (const raw of data.sections) {
    const route = routeRuntimes.find((item) => item.id === raw.routeId)
    let frame: RouteFrame | null = null
    let base: THREE.Vector3 | null = null
    if (route && raw.worldPos) {
      frame = nearestFrameTo(route.frames, raw.worldPos)
      base = raw.worldPos.clone()
      // 断面竖向以巷道底板为基准，避免出现悬浮或埋入底板。
      base.y = frame.p.y
    } else if (route) {
      frame = nearestFrameByPlan(route.frames, raw.s)
      base = frame.p.clone()
    } else if (raw.worldPos) {
      base = raw.worldPos.clone()
      const allFrames = routeRuntimes.flatMap((item) => item.frames)
      if (allFrames.length > 0) frame = nearestFrameTo(allFrames, base)
    }
    if (!base) continue
    if (!frame) {
      frame = {
        p: base.clone(),
        t: new THREE.Vector3(0, 0, -1),
        right: new THREE.Vector3(1, 0, 0),
        plan: raw.s,
      }
    }

    const halfW = clamp(raw.width / 2, 0.45, 6)
    const height = clamp(raw.height, 0.8, 10)
    const profile = archProfilePoints(halfW, height, 20)
    const baseColor = new THREE.Color(route?.colorHex ?? '#8fe7f1').lerp(
      new THREE.Color(0xffffff),
      0.24,
    )

    const group = new THREE.Group()
    group.name = `断面-${raw.id}`
    const right = frame.right.clone().normalize()
    const normal = new THREE.Vector3().crossVectors(right, UP).normalize()
    const basis = new THREE.Matrix4().makeBasis(right, UP, normal)
    group.quaternion.setFromRotationMatrix(basis)
    group.position.copy(base)
    parent.add(group)
    group.updateMatrixWorld(true)

    const lineGeometry = new THREE.BufferGeometry().setFromPoints(
      profile.map((node) => new THREE.Vector3(node.x, node.y, 0)),
    )
    const lineMat = new THREE.LineBasicMaterial({
      color: baseColor.clone(),
      transparent: true,
      opacity: 0.72,
      depthWrite: false,
    })
    const baseLine = new THREE.LineLoop(lineGeometry, lineMat)
    baseLine.name = `断面边线-${raw.id}`
    baseLine.renderOrder = 5
    group.add(baseLine)

    const glowMat = new THREE.LineBasicMaterial({
      color: ACTIVE_COLOR,
      transparent: true,
      opacity: 0.88,
      depthWrite: false,
      blending: THREE.AdditiveBlending,
      toneMapped: false,
    })
    const glowLine = new THREE.LineLoop(lineGeometry, glowMat)
    glowLine.name = `断面高亮-${raw.id}`
    glowLine.renderOrder = 8
    glowLine.visible = false
    group.add(glowLine)

    const glowTubeMat = new THREE.MeshBasicMaterial({
      color: ACTIVE_COLOR,
      transparent: true,
      opacity: 0.9,
      depthWrite: false,
      blending: THREE.AdditiveBlending,
      toneMapped: false,
    })
    const glowCurve = new THREE.CatmullRomCurve3(
      profile.map((node) => new THREE.Vector3(node.x, node.y, 0)),
      true,
      'centripetal',
      0.5,
    )
    const glowTube = new THREE.Mesh(
      new THREE.TubeGeometry(
        glowCurve,
        76,
        clamp(Math.min(halfW, height) * 0.027, 0.034, 0.07),
        6,
        true,
      ),
      glowTubeMat,
    )
    glowTube.name = `断面发光拱-${raw.id}`
    glowTube.renderOrder = 9
    glowTube.visible = false
    group.add(glowTube)

    const shape = new THREE.Shape()
    const firstNode = profile[0]
    if (!firstNode) continue
    shape.moveTo(firstNode.x, firstNode.y)
    for (let i = 1; i < profile.length; i += 1) {
      const node = profile[i]
      if (node) shape.lineTo(node.x, node.y)
    }
    shape.closePath()
    const fillMat = new THREE.MeshBasicMaterial({
      color: baseColor.clone(),
      transparent: true,
      opacity: 0.045,
      depthWrite: false,
      side: THREE.DoubleSide,
      blending: THREE.AdditiveBlending,
      toneMapped: false,
    })
    const fill = new THREE.Mesh(new THREE.ShapeGeometry(shape), fillMat)
    fill.position.z = 0.008
    fill.renderOrder = 4
    fill.name = `断面膜-${raw.id}`
    group.add(fill)

    const pickMat = new THREE.MeshBasicMaterial({
      transparent: true,
      opacity: 0,
      depthWrite: false,
      side: THREE.DoubleSide,
      colorWrite: false,
    })
    const pickMesh = new THREE.Mesh(new THREE.PlaneGeometry(halfW * 2, height), pickMat)
    pickMesh.position.y = height / 2
    pickMesh.userData.pickId = raw.id
    pickMesh.name = `断面拾取面-${raw.id}`
    group.add(pickMesh)
    pickables.push(pickMesh)

    const haloBase = clamp(halfW * 0.55, 0.65, 2.2)
    const haloMat = new THREE.SpriteMaterial({
      map: glowTex,
      color: baseColor.clone(),
      transparent: true,
      opacity: 0.42,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
    })
    const halo = new THREE.Sprite(haloMat)
    halo.position.set(0, height + 0.08, 0.04)
    halo.scale.setScalar(haloBase)
    halo.renderOrder = 8
    group.add(halo)

    const focusBox = new THREE.Box3()
    const localCorner = new THREE.Vector3()
    for (const x of [-halfW - 1.5, halfW + 1.5]) {
      for (const y of [-1.1, height + 1.5]) {
        for (const z of [-3.0, 3.0]) {
          localCorner.set(x, y, z).applyMatrix4(group.matrixWorld)
          focusBox.expandByPoint(localCorner)
        }
      }
    }
    const focusDir = frame.t
      .clone()
      .multiplyScalar(0.9)
      .addScaledVector(right, 0.28)
      .addScaledVector(UP, 0.38)
    focusDir.y = Math.max(focusDir.y, 0.24)
    focusDir.normalize()
    const anchor = new THREE.Vector3(0, height + 0.36, 0).applyMatrix4(group.matrixWorld)

    out.push({
      id: raw.id,
      routeId: raw.routeId,
      sValue: raw.s,
      width: halfW * 2,
      height,
      base: base.clone(),
      right,
      tangent: frame.t.clone(),
      normal,
      focusDir,
      focusBox,
      anchor,
      baseColor,
      lineMat,
      glowMat,
      glowLine,
      glowTube,
      glowTubeMat,
      fillMat,
      halo,
      haloMat,
      haloBase,
      active: false,
    })
    bounds.union(focusBox)
  }
  sectionRuntimes = out
  return bounds
}

// ---------------------------------------------------------------------------
// 测温点
// ---------------------------------------------------------------------------

function buildTemps(data: NormalizedData, parent: THREE.Group, glowTex: THREE.Texture): void {
  const out: TempRuntime[] = []
  let index = 0
  for (const raw of data.temps) {
    if (!raw.worldPos) continue
    const abnormal = raw.abnormal
    const radius = abnormal ? 0.32 : 0.22
    const baseColor = new THREE.Color(abnormal ? TEMP_HOT_CSS : TEMP_NORMAL_CSS)
    const group = new THREE.Group()
    group.name = `测温点-${raw.id}`
    group.position.copy(raw.worldPos)
    parent.add(group)

    const coreMat = new THREE.MeshStandardMaterial({
      color: baseColor.clone(),
      emissive: baseColor.clone(),
      emissiveIntensity: abnormal ? 1.65 : 0.9,
      roughness: 0.3,
      metalness: 0.08,
    })
    const core = new THREE.Mesh(new THREE.SphereGeometry(radius, 16, 12), coreMat)
    core.name = `测温点核心-${raw.id}`
    group.add(core)

    const wireMat = new THREE.LineBasicMaterial({
      color: baseColor.clone(),
      transparent: true,
      opacity: 0.6,
      depthWrite: false,
      blending: THREE.AdditiveBlending,
      toneMapped: false,
    })
    const wire = new THREE.LineSegments(
      new THREE.EdgesGeometry(new THREE.IcosahedronGeometry(radius * (abnormal ? 1.86 : 1.62), 1)),
      wireMat,
    )
    wire.name = `测温点光环-${raw.id}`
    group.add(wire)

    const haloBase = abnormal ? 2.5 : 1.45
    const haloMat = new THREE.SpriteMaterial({
      map: glowTex,
      color: baseColor.clone(),
      transparent: true,
      opacity: abnormal ? 0.76 : 0.5,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
    })
    const halo = new THREE.Sprite(haloMat)
    halo.scale.setScalar(haloBase)
    halo.renderOrder = 9
    group.add(halo)

    const hitMat = new THREE.MeshBasicMaterial({
      transparent: true,
      opacity: 0,
      depthWrite: false,
      colorWrite: false,
    })
    const hit = new THREE.Mesh(new THREE.SphereGeometry(radius * 2.25, 10, 8), hitMat)
    hit.userData.pickId = raw.id
    hit.name = `测温点拾取球-${raw.id}`
    group.add(hit)
    pickables.push(hit)

    const focusBox = new THREE.Box3().setFromCenterAndSize(
      raw.worldPos.clone().addScaledVector(UP, radius * 0.5),
      new THREE.Vector3(abnormal ? 3.0 : 2.4, abnormal ? 3.0 : 2.4, abnormal ? 3.0 : 2.4),
    )
    const phase = index * 1.73 + (abnormal ? 0.6 : 0)
    out.push({
      id: raw.id,
      name: raw.name,
      temp: raw.temp,
      abnormal,
      group,
      baseColor,
      coreMat,
      core,
      wireMat,
      wire,
      halo,
      haloMat,
      haloBase,
      phase,
      focusBox,
      anchor: raw.worldPos.clone().addScaledVector(UP, radius + 0.52),
      active: false,
    })
    index += 1
  }
  tempRuntimes = out
}

// ---------------------------------------------------------------------------
// 地面地块范围、入口拱门尺寸与程序化贴图
// ---------------------------------------------------------------------------

function computeParcelSpec(data: NormalizedData, mainRoute: RouteRuntime | null): ParcelSpec {
  let minX = 0
  let maxX = 0
  let minZ = 0
  let maxZ = 0
  const include = (point: THREE.Vector3): void => {
    minX = Math.min(minX, point.x)
    maxX = Math.max(maxX, point.x)
    minZ = Math.min(minZ, point.z)
    maxZ = Math.max(maxZ, point.z)
  }
  for (const route of data.routes) for (const point of route.worldPoints) include(point)
  for (const section of data.sections) if (section.worldPos) include(section.worldPos)
  for (const temp of data.temps) if (temp.worldPos) include(temp.worldPos)

  const spanX = maxX - minX
  const spanZ = maxZ - minZ
  const sideMargin = clamp(Math.max(13, spanX * 0.25), 13, 25)
  const backMargin = clamp(spanZ * 0.08, 8, 16)
  let xMin = minX - sideMargin
  let xMax = maxX + sideMargin
  const zMax = Math.max(18, maxZ + 6)
  let zMin = minZ - backMargin
  if (xMax - xMin < 48) {
    const mid = (xMin + xMax) / 2
    xMin = mid - 24
    xMax = mid + 24
  }
  if (zMax - zMin < 68) zMin = zMax - 68
  const width = xMax - xMin
  const depth = zMax - zMin
  const thickness = clamp(Math.min(width, depth) * 0.047, 1.8, 3.2)
  const soilDepth = clamp(thickness * 0.24, 0.36, 0.62)
  const radius = clamp(Math.min(width, depth) * 0.055, 1.6, 3.2)

  let cutHole: CutHoleSpec | null = null
  if (mainRoute && mainRoute.frames.length > 1) {
    const frames = mainRoute.frames
    const lastFrame = frames[frames.length - 1]
    const maxPlan = Math.min(16, lastFrame?.plan ?? 0)
    if (maxPlan >= 1.5) {
      let endPlan = Math.min(5, maxPlan)
      for (let i = 1; i < frames.length; i += 1) {
        const frame = frames[i]
        if (!frame) continue
        endPlan = Math.min(maxPlan, Math.max(Math.min(5, maxPlan), frame.plan))
        if (frame.p.y + mainRoute.height + 0.9 < -0.35) break
        if (frame.plan >= maxPlan) break
      }
      let lastIndex = 0
      for (let i = 0; i < frames.length; i += 1) {
        const frame = frames[i]
        if (frame && frame.plan <= endPlan + 0.001) lastIndex = i
      }
      if (lastIndex >= 1) {
        const halo = mainRoute.halfW + 0.55
        const part = frames.slice(0, lastIndex + 1)
        const left: PointXZ[] = []
        const right: PointXZ[] = []
        for (const frame of part) {
          left.push([
            clamp(frame.p.x - frame.right.x * halo, xMin + 1.1, xMax - 1.1),
            clamp(frame.p.z - frame.right.z * halo, zMin + 1.1, zMax - 1.1),
          ])
          right.push([
            clamp(frame.p.x + frame.right.x * halo, xMin + 1.1, xMax - 1.1),
            clamp(frame.p.z + frame.right.z * halo, zMin + 1.1, zMax - 1.1),
          ])
        }
        const polygon = [...left, ...right.reverse()]
        if (polygon.length >= 6) cutHole = { polygon, halo, frames: part }
      }
    }
  }

  return {
    xMin,
    xMax,
    zMin,
    zMax,
    width,
    depth,
    thickness,
    soilDepth,
    radius,
    cutHole,
  }
}

function computePortalSpec(mainRoute: RouteRuntime | null): PortalSpec {
  const doorW = clamp(mainRoute ? mainRoute.halfW * 2 : 4.2, 3.2, 8)
  const doorH = clamp(mainRoute ? mainRoute.height : 3.6, 2.8, 6.8)
  const halfW = doorW / 2
  const { spring, rise } = archShapeParams(halfW, doorH)
  const ring = clamp(doorW * 0.125, 0.42, 0.64)
  const facadeW = doorW + ring * 2 + 1.15
  const signW = clamp(doorW * 0.88, 2.8, 4.5)
  const signH = signW / 4.65
  const signBottom = doorH + ring + 0.24
  const signCenterY = signBottom + signH / 2
  const facadeH = Math.max(doorH + ring + 1.25, signBottom + signH + 0.28)
  const facadeD = 1.05
  const pilasterW = 0.56
  const totalW = facadeW + pilasterW * 2
  const topY = facadeH + 0.3 + 0.3
  const focusBox = new THREE.Box3(
    new THREE.Vector3(-(totalW / 2 + 2.6), -0.15, -2.5),
    new THREE.Vector3(totalW / 2 + 2.6, topY + 0.65, 4.8),
  )
  const groundHalf = Math.max(totalW / 2 + 4.2, 8.4)
  const groundFocusBox = new THREE.Box3(
    new THREE.Vector3(-groundHalf, -0.15, -1.9),
    new THREE.Vector3(groundHalf, topY + 0.65, 8.4),
  )
  return {
    doorW,
    doorH,
    halfW,
    spring,
    rise,
    ring,
    facadeW,
    facadeH,
    facadeD,
    pilasterW,
    totalW,
    frontZ: 0.28,
    topY,
    signW,
    signH,
    signCenterY,
    focusBox,
    groundFocusBox,
    anchor: new THREE.Vector3(0, topY + 0.55, 0.3),
  }
}

interface CanvasPaint {
  (ctx: CanvasRenderingContext2D, width: number, height: number): void
}

function createCanvasTexture(width: number, height: number, paint: CanvasPaint): THREE.CanvasTexture {
  const canvas = document.createElement('canvas')
  canvas.width = width
  canvas.height = height
  const ctx = canvas.getContext('2d')
  if (ctx) paint(ctx, width, height)
  const texture = new THREE.CanvasTexture(canvas)
  texture.colorSpace = THREE.SRGBColorSpace
  texture.anisotropy = Math.min(8, renderer?.capabilities.getMaxAnisotropy() ?? 4)
  return texture
}

function drawRoundedRect(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  width: number,
  height: number,
  radius: number,
): void {
  const r = Math.min(radius, width / 2, height / 2)
  ctx.beginPath()
  ctx.moveTo(x + r, y)
  ctx.lineTo(x + width - r, y)
  ctx.quadraticCurveTo(x + width, y, x + width, y + r)
  ctx.lineTo(x + width, y + height - r)
  ctx.quadraticCurveTo(x + width, y + height, x + width - r, y + height)
  ctx.lineTo(x + r, y + height)
  ctx.quadraticCurveTo(x, y + height, x, y + height - r)
  ctx.lineTo(x, y + r)
  ctx.quadraticCurveTo(x, y, x + r, y)
  ctx.closePath()
}

function makeGlowTexture(): THREE.CanvasTexture {
  return createCanvasTexture(128, 128, (ctx, width, height) => {
    const gradient = ctx.createRadialGradient(width / 2, height / 2, 0, width / 2, height / 2, width / 2)
    gradient.addColorStop(0, 'rgba(255,255,255,0.96)')
    gradient.addColorStop(0.22, 'rgba(255,255,255,0.5)')
    gradient.addColorStop(0.56, 'rgba(255,255,255,0.14)')
    gradient.addColorStop(1, 'rgba(255,255,255,0)')
    ctx.fillStyle = gradient
    ctx.fillRect(0, 0, width, height)
  })
}

function makeGrassTexture(): THREE.CanvasTexture {
  const rnd = seededRandom(912701)
  const texture = createCanvasTexture(512, 512, (ctx, width, height) => {
    ctx.fillStyle = '#3d625a'
    ctx.fillRect(0, 0, width, height)
    const patches = ['#486f62', '#365b55', '#53766a', '#2f5651', '#5b7b6a']
    for (let i = 0; i < 34; i += 1) {
      const x = rnd() * width
      const y = rnd() * height
      const radius = 30 + rnd() * 90
      const gradient = ctx.createRadialGradient(x, y, 0, x, y, radius)
      const color = patches[Math.floor(rnd() * patches.length)] ?? '#486f62'
      gradient.addColorStop(0, color)
      gradient.addColorStop(1, 'rgba(0,0,0,0)')
      ctx.globalAlpha = 0.24 + rnd() * 0.18
      ctx.fillStyle = gradient
      ctx.fillRect(x - radius, y - radius, radius * 2, radius * 2)
    }
    ctx.globalAlpha = 0.055
    for (let x = -height; x < width + height; x += 42) {
      ctx.fillStyle = '#d2e8ce'
      ctx.beginPath()
      ctx.moveTo(x, 0)
      ctx.lineTo(x + 19, 0)
      ctx.lineTo(x + 19 + height, height)
      ctx.lineTo(x + height, height)
      ctx.closePath()
      ctx.fill()
    }
    const blades = ['#7eaa82', '#6a9876', '#94b68a', '#2e5b50', '#547c62', '#a3bd8f']
    for (let i = 0; i < 6200; i += 1) {
      const x = rnd() * width
      const y = rnd() * height
      ctx.globalAlpha = 0.22 + rnd() * 0.45
      ctx.strokeStyle = blades[Math.floor(rnd() * blades.length)] ?? '#7eaa82'
      ctx.lineWidth = 0.8 + rnd() * 1.1
      ctx.beginPath()
      ctx.moveTo(x, y)
      ctx.lineTo(x + (rnd() - 0.5) * 3.5, y - 2 - rnd() * 6)
      ctx.stroke()
    }
    for (let i = 0; i < 90; i += 1) {
      ctx.globalAlpha = 0.2 + rnd() * 0.3
      ctx.fillStyle = rnd() > 0.72 ? '#d8d3a1' : '#9ab58e'
      ctx.beginPath()
      ctx.arc(rnd() * width, rnd() * height, 0.8 + rnd() * 1.6, 0, Math.PI * 2)
      ctx.fill()
    }
    ctx.globalAlpha = 1
  })
  texture.wrapS = texture.wrapT = THREE.RepeatWrapping
  texture.repeat.set(1 / 7.6, 1 / 7.6)
  return texture
}

function makePavingTexture(): THREE.CanvasTexture {
  const rnd = seededRandom(44128)
  const texture = createCanvasTexture(512, 512, (ctx, width, height) => {
    const background = ctx.createLinearGradient(0, 0, width, height)
    background.addColorStop(0, '#3f5563')
    background.addColorStop(1, '#2b3f4e')
    ctx.fillStyle = background
    ctx.fillRect(0, 0, width, height)
    ctx.strokeStyle = 'rgba(189,220,231,0.13)'
    ctx.lineWidth = 2
    for (let i = 0; i <= 4; i += 1) {
      const p = (i * width) / 4
      ctx.beginPath()
      ctx.moveTo(p, 0)
      ctx.lineTo(p, height)
      ctx.stroke()
      ctx.beginPath()
      ctx.moveTo(0, p)
      ctx.lineTo(width, p)
      ctx.stroke()
    }
    for (let i = 0; i < 1800; i += 1) {
      ctx.globalAlpha = 0.05 + rnd() * 0.09
      ctx.fillStyle = rnd() > 0.5 ? '#c8e0e6' : '#0b1c28'
      const size = 1 + rnd() * 4
      ctx.fillRect(rnd() * width, rnd() * height, size, size)
    }
    ctx.globalAlpha = 1
  })
  texture.wrapS = texture.wrapT = THREE.RepeatWrapping
  texture.repeat.set(0.4, 0.4)
  return texture
}

function makeRoadTexture(): THREE.CanvasTexture {
  const rnd = seededRandom(70126)
  const texture = createCanvasTexture(512, 512, (ctx, width, height) => {
    ctx.fillStyle = '#203342'
    ctx.fillRect(0, 0, width, height)
    for (let i = 0; i < 3600; i += 1) {
      ctx.globalAlpha = 0.06 + rnd() * 0.11
      ctx.fillStyle = rnd() > 0.5 ? '#9bbccc' : '#071520'
      const size = 1 + rnd() * 2.2
      ctx.fillRect(rnd() * width, rnd() * height, size, size)
    }
    ctx.globalAlpha = 0.08
    ctx.fillStyle = '#d2e4e9'
    ctx.fillRect(20, 0, 5, height)
    ctx.fillRect(width - 25, 0, 5, height)
    ctx.globalAlpha = 1
  })
  texture.wrapS = texture.wrapT = THREE.RepeatWrapping
  texture.repeat.set(0.32, 0.32)
  return texture
}

function makeSignTexture(): THREE.CanvasTexture {
  return createCanvasTexture(1024, 220, (ctx, width, height) => {
    const background = ctx.createLinearGradient(0, 0, 0, height)
    background.addColorStop(0, '#112d3e')
    background.addColorStop(1, '#071b29')
    ctx.fillStyle = background
    ctx.fillRect(0, 0, width, height)
    const glow = ctx.createRadialGradient(width / 2, height * 0.3, 10, width / 2, height * 0.5, width * 0.62)
    glow.addColorStop(0, 'rgba(84,180,199,0.22)')
    glow.addColorStop(1, 'rgba(0,0,0,0)')
    ctx.fillStyle = glow
    ctx.fillRect(0, 0, width, height)
    drawRoundedRect(ctx, 11, 11, width - 22, height - 22, 26)
    ctx.strokeStyle = 'rgba(131,210,218,0.5)'
    ctx.lineWidth = 3
    ctx.stroke()
    drawRoundedRect(ctx, 22, 22, width - 44, height - 44, 19)
    ctx.strokeStyle = 'rgba(242,202,136,0.34)'
    ctx.lineWidth = 1.5
    ctx.stroke()
    ctx.fillStyle = '#f1f8fa'
    ctx.textAlign = 'center'
    ctx.textBaseline = 'middle'
    ctx.font = '600 108px "Microsoft YaHei", "Noto Sans CJK SC", "PingFang SC", sans-serif'
    ctx.fillText('模拟矿井', width / 2, 93)
    ctx.fillStyle = '#9edce0'
    ctx.font = '500 30px "Microsoft YaHei", "Noto Sans CJK SC", "PingFang SC", sans-serif'
    ctx.fillText('教 学 实 践 基 地', width / 2, 174)
    ctx.fillStyle = 'rgba(255,202,126,0.8)'
    for (const side of [-1, 1]) {
      const start = width / 2 + side * 330
      ctx.fillRect(start - 55, 91, 110, 2)
      ctx.beginPath()
      ctx.moveTo(start + side * 62, 85)
      ctx.lineTo(start + side * 72, 92)
      ctx.lineTo(start + side * 62, 99)
      ctx.closePath()
      ctx.fill()
    }
  })
}

function makePortalInteriorTexture(): THREE.CanvasTexture {
  return createCanvasTexture(256, 256, (ctx, width, height) => {
    const gradient = ctx.createLinearGradient(0, 0, 0, height)
    gradient.addColorStop(0, '#03090f')
    gradient.addColorStop(0.64, '#06131d')
    gradient.addColorStop(1, '#010305')
    ctx.fillStyle = gradient
    ctx.fillRect(0, 0, width, height)
    const glow = ctx.createRadialGradient(width / 2, height * 0.78, 2, width / 2, height * 0.78, width * 0.34)
    glow.addColorStop(0, 'rgba(255,177,96,0.32)')
    glow.addColorStop(0.4, 'rgba(108,164,178,0.11)')
    glow.addColorStop(1, 'rgba(0,0,0,0)')
    ctx.fillStyle = glow
    ctx.fillRect(0, 0, width, height)
    ctx.strokeStyle = 'rgba(124,187,201,0.14)'
    ctx.lineWidth = 1.5
    ctx.strokeRect(22, 16, width - 44, height - 14)
  })
}

// ---------------------------------------------------------------------------
// 地面拱门：带厚度的混凝土门墙、拱圈、壁柱、匾额与灯饰
// ---------------------------------------------------------------------------

function buildPortal(parent: THREE.Group, spec: PortalSpec, glowTex: THREE.Texture): PortalRuntime {
  const group = new THREE.Group()
  group.name = '地面拱门'
  parent.add(group)
  const {
    doorW,
    doorH,
    halfW,
    spring,
    rise,
    ring,
    facadeW,
    facadeH,
    facadeD,
    pilasterW,
    frontZ,
    signW,
    signH,
    signCenterY,
  } = spec

  const concreteMat = new THREE.MeshStandardMaterial({
    color: 0xaebfc8,
    roughness: 0.86,
    metalness: 0.04,
  })
  const concreteLightMat = new THREE.MeshStandardMaterial({
    color: 0xc5d3d9,
    roughness: 0.8,
    metalness: 0.04,
  })
  const concreteDarkMat = new THREE.MeshStandardMaterial({
    color: 0x738a96,
    roughness: 0.9,
    metalness: 0.04,
  })
  const facadeMat = new THREE.MeshStandardMaterial({
    color: 0xaebfc8,
    emissive: 0x000000,
    emissiveIntensity: 0,
    roughness: 0.86,
    metalness: 0.04,
  })
  const ringMat = new THREE.MeshStandardMaterial({
    color: 0xc4d2d8,
    emissive: 0x000000,
    emissiveIntensity: 0,
    roughness: 0.82,
    metalness: 0.04,
  })

  const facadeShape = new THREE.Shape()
  const topCorner = 0.24
  facadeShape.moveTo(-facadeW / 2, 0)
  facadeShape.lineTo(-facadeW / 2, facadeH - topCorner)
  facadeShape.quadraticCurveTo(-facadeW / 2, facadeH, -facadeW / 2 + topCorner, facadeH)
  facadeShape.lineTo(facadeW / 2 - topCorner, facadeH)
  facadeShape.quadraticCurveTo(facadeW / 2, facadeH, facadeW / 2, facadeH - topCorner)
  facadeShape.lineTo(facadeW / 2, 0)
  facadeShape.lineTo(halfW, 0)
  facadeShape.lineTo(halfW, spring)
  facadeShape.absellipse(0, spring, halfW, rise, 0, Math.PI, false, 0)
  facadeShape.lineTo(-halfW, 0)
  facadeShape.closePath()

  const facadeGeom = new THREE.ExtrudeGeometry(facadeShape, {
    depth: facadeD,
    steps: 1,
    curveSegments: 24,
    bevelEnabled: true,
    bevelThickness: 0.07,
    bevelSize: 0.06,
    bevelSegments: 3,
  })
  facadeGeom.computeVertexNormals()
  facadeGeom.computeBoundingBox()
  const facadeMaxZ = facadeGeom.boundingBox?.max.z ?? facadeD
  const facadeMinZ = facadeGeom.boundingBox?.min.z ?? 0
  const facadeThickness = facadeMaxZ - facadeMinZ
  const facadeZ = frontZ - facadeMaxZ
  const facadeMesh = new THREE.Mesh(facadeGeom, facadeMat)
  facadeMesh.position.z = facadeZ
  facadeMesh.castShadow = true
  facadeMesh.receiveShadow = true
  facadeMesh.userData.pickId = 'portal'
  facadeMesh.name = '拱门混凝土门墙'
  group.add(facadeMesh)
  pickables.push(facadeMesh)

  const ringShape = new THREE.Shape()
  const outerHalf = halfW + ring
  const outerRise = rise + ring
  ringShape.moveTo(-outerHalf, 0)
  ringShape.lineTo(-outerHalf, spring)
  ringShape.absellipse(0, spring, outerHalf, outerRise, Math.PI, 0, true, 0)
  ringShape.lineTo(outerHalf, 0)
  ringShape.lineTo(halfW, 0)
  ringShape.lineTo(halfW, spring)
  ringShape.absellipse(0, spring, halfW, rise, 0, Math.PI, false, 0)
  ringShape.lineTo(-halfW, 0)
  ringShape.closePath()

  const ringDepth = 0.38
  const ringGeom = new THREE.ExtrudeGeometry(ringShape, {
    depth: ringDepth,
    steps: 1,
    curveSegments: 24,
    bevelEnabled: true,
    bevelThickness: 0.055,
    bevelSize: 0.05,
    bevelSegments: 2,
  })
  ringGeom.computeVertexNormals()
  ringGeom.computeBoundingBox()
  const ringMaxZ = ringGeom.boundingBox?.max.z ?? ringDepth
  const ringFrontZ = frontZ + 0.43
  const ringMesh = new THREE.Mesh(ringGeom, ringMat)
  ringMesh.position.z = ringFrontZ - ringMaxZ
  ringMesh.castShadow = true
  ringMesh.receiveShadow = true
  ringMesh.userData.pickId = 'portal'
  ringMesh.name = '混凝土拱圈'
  group.add(ringMesh)
  pickables.push(ringMesh)

  // 拱圈分缝：让混凝土拱圈呈现分块预制质感。
  const groovePoints: number[] = []
  for (let degrees = 18; degrees <= 162; degrees += 16) {
    const theta = (degrees * Math.PI) / 180
    const cos = Math.cos(theta)
    const sin = Math.sin(theta)
    groovePoints.push(halfW * cos, spring + rise * sin, ringFrontZ + 0.003)
    groovePoints.push(outerHalf * cos, spring + outerRise * sin, ringFrontZ + 0.003)
  }
  for (const side of [-1, 1]) {
    groovePoints.push(
      side * halfW, spring * 0.44, ringFrontZ + 0.003,
      side * outerHalf, spring * 0.44, ringFrontZ + 0.003,
      side * halfW, spring * 0.72, ringFrontZ + 0.003,
      side * outerHalf, spring * 0.72, ringFrontZ + 0.003,
    )
  }
  const grooveGeometry = new THREE.BufferGeometry()
  grooveGeometry.setAttribute('position', new THREE.Float32BufferAttribute(groovePoints, 3))
  const grooves = new THREE.LineSegments(
    grooveGeometry,
    new THREE.LineBasicMaterial({ color: 0x526b78, transparent: true, opacity: 0.6 }),
  )
  grooves.name = '拱圈分缝线'
  group.add(grooves)

  for (const side of [-1, 1]) {
    const pilasterX = side * (facadeW / 2 + pilasterW / 2 - 0.055)
    const pilasterHeight = facadeH + 0.28
    const pilaster = new THREE.Mesh(
      new THREE.BoxGeometry(pilasterW, pilasterHeight, facadeD + 0.24),
      concreteMat,
    )
    pilaster.position.set(pilasterX, pilasterHeight / 2, frontZ + 0.015 - (facadeD + 0.24) / 2)
    pilaster.castShadow = true
    pilaster.receiveShadow = true
    pilaster.userData.pickId = 'portal'
    pilaster.name = '门柱壁柱'
    group.add(pilaster)
    pickables.push(pilaster)

    const plinth = new THREE.Mesh(
      new THREE.BoxGeometry(pilasterW + 0.36, 0.43, facadeD + 0.62),
      concreteDarkMat,
    )
    plinth.position.set(pilasterX, 0.215, frontZ + 0.055 - (facadeD + 0.62) / 2)
    plinth.castShadow = true
    plinth.receiveShadow = true
    plinth.userData.pickId = 'portal'
    plinth.name = '柱脚基座'
    group.add(plinth)
    pickables.push(plinth)

    const capital = new THREE.Mesh(
      new THREE.BoxGeometry(pilasterW + 0.25, 0.2, facadeD + 0.42),
      concreteLightMat,
    )
    capital.position.set(pilasterX, facadeH + 0.18, frontZ + 0.045 - (facadeD + 0.42) / 2)
    capital.castShadow = true
    capital.receiveShadow = true
    capital.userData.pickId = 'portal'
    capital.name = '柱头线脚'
    group.add(capital)
    pickables.push(capital)
  }

  const cornice = new THREE.Mesh(
    new THREE.BoxGeometry(facadeW + 0.62, 0.16, facadeD + 0.34),
    concreteDarkMat,
  )
  cornice.position.set(0, facadeH + 0.08, frontZ + 0.075 - (facadeD + 0.34) / 2)
  cornice.castShadow = true
  cornice.receiveShadow = true
  cornice.userData.pickId = 'portal'
  cornice.name = '檐口线脚'
  group.add(cornice)
  pickables.push(cornice)

  const capWidth = facadeW + pilasterW * 2 + 0.86
  const topCap = new THREE.Mesh(
    new THREE.BoxGeometry(capWidth, 0.3, facadeD + 0.72),
    concreteLightMat,
  )
  topCap.position.set(0, facadeH + 0.43, frontZ + 0.115 - (facadeD + 0.72) / 2)
  topCap.castShadow = true
  topCap.receiveShadow = true
  topCap.userData.pickId = 'portal'
  topCap.name = '拱门压顶'
  group.add(topCap)
  pickables.push(topCap)

  const plaqueTablet = new THREE.Mesh(
    new THREE.BoxGeometry(signW + 0.24, signH + 0.18, 0.12),
    new THREE.MeshStandardMaterial({ color: 0x0b2333, roughness: 0.55, metalness: 0.35 }),
  )
  plaqueTablet.position.set(0, signCenterY, frontZ + 0.034)
  plaqueTablet.castShadow = true
  plaqueTablet.userData.pickId = 'portal'
  plaqueTablet.name = '拱门匾额底板'
  group.add(plaqueTablet)
  pickables.push(plaqueTablet)

  const signTexture = makeSignTexture()
  const plaque = new THREE.Mesh(
    new THREE.PlaneGeometry(signW, signH),
    new THREE.MeshBasicMaterial({ map: signTexture, toneMapped: false }),
  )
  plaque.position.set(0, signCenterY, frontZ + 0.097)
  plaque.userData.pickId = 'portal'
  plaque.name = '拱门匾额“模拟矿井”'
  group.add(plaque)
  pickables.push(plaque)

  const sconceMat = new THREE.MeshStandardMaterial({
    color: 0xffe7bd,
    emissive: 0xffb45e,
    emissiveIntensity: 2.6,
    roughness: 0.35,
    metalness: 0,
  })
  const sconceGlowMat = new THREE.SpriteMaterial({
    map: glowTex,
    color: 0xffc77c,
    transparent: true,
    opacity: 0.72,
    blending: THREE.AdditiveBlending,
    depthWrite: false,
  })
  for (const side of [-1, 1]) {
    const sconceX = side * (signW / 2 + 0.48)
    const sconce = new THREE.Mesh(new THREE.SphereGeometry(0.075, 12, 10), sconceMat)
    sconce.position.set(sconceX, signCenterY, frontZ + 0.07)
    sconce.name = '拱门壁灯'
    group.add(sconce)
    const glow = new THREE.Sprite(sconceGlowMat)
    glow.position.copy(sconce.position)
    glow.scale.setScalar(0.85)
    group.add(glow)
  }

  const interiorMat = new THREE.MeshBasicMaterial({
    map: makePortalInteriorTexture(),
    toneMapped: false,
  })
  const occluder = new THREE.Mesh(new THREE.PlaneGeometry(doorW * 1.06, doorH * 1.06), interiorMat)
  occluder.position.set(0, doorH / 2, frontZ - facadeThickness - 0.045)
  occluder.visible = false
  occluder.name = '地面视角拱门内侧暗幕'
  group.add(occluder)
  occluder.userData.pickId = 'portal'
  pickables.push(occluder)

  const highlightGroup = new THREE.Group()
  highlightGroup.name = '拱门高亮'
  const highlightMat = new THREE.LineBasicMaterial({
    color: ACTIVE_COLOR,
    transparent: true,
    opacity: 0.86,
    depthTest: false,
    depthWrite: false,
    blending: THREE.AdditiveBlending,
    toneMapped: false,
  })
  const facadeEdges = new THREE.LineSegments(new THREE.EdgesGeometry(facadeGeom, 32), highlightMat)
  facadeEdges.position.copy(facadeMesh.position)
  facadeEdges.renderOrder = 10
  highlightGroup.add(facadeEdges)
  const ringEdges = new THREE.LineSegments(new THREE.EdgesGeometry(ringGeom, 32), highlightMat)
  ringEdges.position.copy(ringMesh.position)
  ringEdges.renderOrder = 10
  highlightGroup.add(ringEdges)

  const haloBase = clamp(signW * 0.88, 2.2, 4.2)
  const haloMat = new THREE.SpriteMaterial({
    map: glowTex,
    color: 0xffc66e,
    transparent: true,
    opacity: 0.5,
    blending: THREE.AdditiveBlending,
    depthWrite: false,
  })
  const halo = new THREE.Sprite(haloMat)
  halo.position.set(0, spec.topY + 0.22, frontZ + 0.18)
  halo.scale.setScalar(haloBase)
  halo.renderOrder = 11
  highlightGroup.add(halo)
  highlightGroup.visible = false
  group.add(highlightGroup)

  return {
    spec,
    facadeMat,
    ringMat,
    highlightGroup,
    highlightMat,
    halo,
    haloMat,
    haloBase,
    occluder,
    focusBox: spec.focusBox.clone(),
    focusDir: PORTAL_DIR.clone(),
    anchor: spec.anchor.clone(),
    active: false,
  }
}

// ---------------------------------------------------------------------------
// 地面地块、铺装、草坡、植被与场地小品
// ---------------------------------------------------------------------------

function roundedRectXZ(xMin: number, xMax: number, zMin: number, zMax: number, radius: number): PointXZ[] {
  const points: PointXZ[] = []
  const r = Math.min(radius, (xMax - xMin) / 2, (zMax - zMin) / 2)
  const corners = [
    { cx: xMax - r, cz: zMin + r, start: -Math.PI / 2, end: 0 },
    { cx: xMax - r, cz: zMax - r, start: 0, end: Math.PI / 2 },
    { cx: xMin + r, cz: zMax - r, start: Math.PI / 2, end: Math.PI },
    { cx: xMin + r, cz: zMin + r, start: Math.PI, end: Math.PI * 1.5 },
  ]
  for (const corner of corners) {
    for (let i = 0; i <= 7; i += 1) {
      const angle = corner.start + ((corner.end - corner.start) * i) / 7
      points.push([corner.cx + r * Math.cos(angle), corner.cz + r * Math.sin(angle)])
    }
  }
  return points
}

function roundedRectShapeLocal(width: number, depth: number, radius: number): THREE.Shape {
  const halfW = width / 2
  const halfD = depth / 2
  const r = Math.min(radius, halfW, halfD)
  const corners = [
    { cx: halfW - r, cy: -halfD + r, start: -Math.PI / 2, end: 0 },
    { cx: halfW - r, cy: halfD - r, start: 0, end: Math.PI / 2 },
    { cx: -halfW + r, cy: halfD - r, start: Math.PI / 2, end: Math.PI },
    { cx: -halfW + r, cy: -halfD + r, start: Math.PI, end: Math.PI * 1.5 },
  ]
  const points: THREE.Vector2[] = []
  for (const corner of corners) {
    for (let i = 0; i <= 7; i += 1) {
      const angle = corner.start + ((corner.end - corner.start) * i) / 7
      points.push(new THREE.Vector2(corner.cx + r * Math.cos(angle), corner.cy + r * Math.sin(angle)))
    }
  }
  return new THREE.Shape(points)
}

function createFlatPad(
  parent: THREE.Group,
  width: number,
  depth: number,
  radius: number,
  thickness: number,
  material: THREE.Material,
  centerZ: number,
  topY: number,
): THREE.Mesh {
  const geometry = new THREE.ExtrudeGeometry(roundedRectShapeLocal(width, depth, radius), {
    depth: thickness,
    steps: 1,
    bevelEnabled: false,
    curveSegments: 1,
  })
  geometry.rotateX(-Math.PI / 2)
  const mesh = new THREE.Mesh(geometry, material)
  mesh.position.set(0, topY - thickness, centerZ)
  parent.add(mesh)
  return mesh
}

function assignExtrudeMaterialGroups(geometry: THREE.BufferGeometry): void {
  geometry.clearGroups()
  const positions = geometry.getAttribute('position')
  const normals = geometry.getAttribute('normal')
  if (!positions || !normals) return
  const triangleCount = Math.floor(positions.count / 3)
  let runStart = 0
  let runMaterial = -1
  let runCount = 0
  const flush = (): void => {
    if (runCount > 0 && runMaterial >= 0) geometry.addGroup(runStart * 3, runCount * 3, runMaterial)
  }
  for (let triangle = 0; triangle < triangleCount; triangle += 1) {
    let normalY = 0
    for (let corner = 0; corner < 3; corner += 1) {
      normalY += normals.getY(triangle * 3 + corner) || 0
    }
    const material = normalY > 0.45 ? 0 : normalY < -0.45 ? 2 : 1
    if (material !== runMaterial) {
      flush()
      runStart = triangle
      runMaterial = material
      runCount = 1
    } else {
      runCount += 1
    }
  }
  flush()
}

function worldPolygonShape(polygon: PointXZ[]): THREE.Shape {
  return new THREE.Shape(polygon.map(([x, z]) => new THREE.Vector2(x, -z)))
}

function pointInPolygon2D(x: number, z: number, polygon: PointXZ[]): boolean {
  let inside = false
  for (let i = 0, j = polygon.length - 1; i < polygon.length; j = i, i += 1) {
    const a = polygon[i]
    const b = polygon[j]
    if (!a || !b) continue
    if ((a[1] > z) !== (b[1] > z) && x < ((b[0] - a[0]) * (z - a[1])) / (b[1] - a[1] || 1e-9) + a[0]) {
      inside = !inside
    }
  }
  return inside
}

function distanceToSegment2D(
  x: number,
  z: number,
  ax: number,
  az: number,
  bx: number,
  bz: number,
): number {
  const dx = bx - ax
  const dz = bz - az
  const lengthSquared = dx * dx + dz * dz
  const t = lengthSquared > 0 ? clamp(((x - ax) * dx + (z - az) * dz) / lengthSquared, 0, 1) : 0
  return Math.hypot(x - (ax + dx * t), z - (az + dz * t))
}

function distanceToPolygonEdge2D(x: number, z: number, polygon: PointXZ[]): number {
  let best = Infinity
  for (let i = 0; i < polygon.length; i += 1) {
    const a = polygon[i]
    const b = polygon[(i + 1) % polygon.length]
    if (!a || !b) continue
    best = Math.min(best, distanceToSegment2D(x, z, a[0], a[1], b[0], b[1]))
  }
  return best
}

function buildGround(
  parent: THREE.Group,
  parcel: ParcelSpec,
  portalSpec: PortalSpec,
  glowTex: THREE.Texture,
): void {
  const grassTexture = makeGrassTexture()
  const pavingTexture = makePavingTexture()
  const roadTexture = makeRoadTexture()

  const grassMat = new THREE.MeshStandardMaterial({
    map: grassTexture,
    color: 0xffffff,
    roughness: 0.94,
    metalness: 0,
    side: THREE.DoubleSide,
  })
  const soilSideMat = new THREE.MeshStandardMaterial({
    color: 0x2a4447,
    roughness: 0.95,
    metalness: 0.02,
    side: THREE.DoubleSide,
  })
  const rockMat = new THREE.MeshStandardMaterial({
    color: 0x1c3445,
    roughness: 0.82,
    metalness: 0.16,
    side: THREE.DoubleSide,
  })
  const hiddenCapMat = new THREE.MeshBasicMaterial({ visible: false })

  const outline = roundedRectXZ(parcel.xMin, parcel.xMax, parcel.zMin, parcel.zMax, parcel.radius)
  const groundShape = worldPolygonShape(outline)
  if (parcel.cutHole) {
    const holePath = new THREE.Path(
      parcel.cutHole.polygon.map(([x, z]) => new THREE.Vector2(x, -z)),
    )
    groundShape.holes.push(holePath)
  }
  const soilGeom = new THREE.ExtrudeGeometry(groundShape, {
    depth: parcel.soilDepth,
    steps: 1,
    bevelEnabled: false,
    curveSegments: 1,
  })
  soilGeom.rotateX(-Math.PI / 2)
  assignExtrudeMaterialGroups(soilGeom)
  const soilMesh = new THREE.Mesh(soilGeom, [grassMat, soilSideMat, hiddenCapMat])
  soilMesh.position.y = -parcel.soilDepth
  soilMesh.receiveShadow = true
  soilMesh.name = '表土植被层'
  soilMesh.userData.isSoil = true
  parent.add(soilMesh)

  const rockDepth = Math.max(parcel.thickness - parcel.soilDepth, 0.6)
  const rockGeom = new THREE.ExtrudeGeometry(groundShape, {
    depth: rockDepth,
    steps: 1,
    bevelEnabled: false,
    curveSegments: 1,
  })
  rockGeom.rotateX(-Math.PI / 2)
  assignExtrudeMaterialGroups(rockGeom)
  const rockMesh = new THREE.Mesh(rockGeom, [hiddenCapMat, rockMat, hiddenCapMat])
  rockMesh.position.y = -parcel.soilDepth - rockDepth - 0.015
  rockMesh.receiveShadow = true
  rockMesh.name = '基岩地块'
  parent.add(rockMesh)

  slabMaterials.push(
    { material: grassMat, glassOpacity: 0.44, solidOpacity: 1 },
    { material: soilSideMat, glassOpacity: 0.82, solidOpacity: 1 },
    { material: rockMat, glassOpacity: 0.78, solidOpacity: 1 },
  )
  slabMeshes.push(soilMesh, rockMesh)

  if (parcel.cutHole) {
    const lidGeom = new THREE.ShapeGeometry(worldPolygonShape(parcel.cutHole.polygon), 1)
    lidGeom.rotateX(-Math.PI / 2)
    const lid = new THREE.Mesh(lidGeom, grassMat)
    lid.position.y = 0.012
    lid.receiveShadow = true
    lid.visible = false
    lid.name = '地块入口开洞盖板'
    parent.add(lid)
    groundLid = lid
  }

  const outlineMaterial = new THREE.LineBasicMaterial({
    color: 0xa8ced8,
    transparent: true,
    opacity: 0.24,
    depthWrite: false,
  })
  const outlineLoop = new THREE.LineLoop(
    new THREE.BufferGeometry().setFromPoints(
      outline.map(([x, z]) => new THREE.Vector3(x, 0.018, z)),
    ),
    outlineMaterial,
  )
  outlineLoop.name = '地块边界线'
  parent.add(outlineLoop)

  const concreteMat = new THREE.MeshStandardMaterial({
    color: 0x8fa5b0,
    roughness: 0.84,
    metalness: 0.06,
  })
  const paintMat = new THREE.MeshStandardMaterial({
    color: 0xd7dfda,
    roughness: 0.74,
    metalness: 0.02,
        emissive: 0x152b2c,
    emissiveIntensity: 0.28,
  })
  const lineMat = new THREE.MeshStandardMaterial({
    color: 0xe6bd76,
    emissive: 0x6f4a1f,
    emissiveIntensity: 0.5,
    roughness: 0.62,
    metalness: 0.2,
  })

  const plazaW = Math.max(portalSpec.totalW + 3.2, 11.4)
  const plazaDepth = 8.6
  const plazaStart = portalSpec.frontZ + 0.04
  const plazaCenterZ = plazaStart + plazaDepth / 2
  const plazaEnd = plazaStart + plazaDepth
  const plazaMat = new THREE.MeshStandardMaterial({
    map: pavingTexture,
    roughness: 0.82,
    metalness: 0.08,
  })
  const plaza = createFlatPad(parent, plazaW, plazaDepth, 0.7, 0.085, plazaMat, plazaCenterZ, 0.034)
  plaza.receiveShadow = true
  plaza.name = '拱门前铺装广场'

  const roadW = 6.4
  const roadStart = plazaEnd - 0.15
  const roadEnd = parcel.zMax - 0.8
  const roadLength = roadEnd - roadStart
  if (roadLength > 2.2) {
    const roadCenter = (roadStart + roadEnd) / 2
    const roadMat = new THREE.MeshStandardMaterial({
      map: roadTexture,
      roughness: 0.9,
      metalness: 0.04,
    })
    const road = createFlatPad(parent, roadW, roadLength, 0.3, 0.06, roadMat, roadCenter, 0.019)
    road.receiveShadow = true
    road.name = '入场道路'
    for (const side of [-1, 1]) {
      const curb = new THREE.Mesh(
        new THREE.BoxGeometry(0.19, 0.15, roadLength),
        concreteMat,
      )
      curb.position.set(side * (roadW / 2 + 0.14), 0.04, roadCenter)
      curb.castShadow = true
      curb.receiveShadow = true
      parent.add(curb)
    }
    for (let z = roadStart + 2.4; z < roadEnd - 1; z += 2.8) {
      const dash = new THREE.Mesh(new THREE.BoxGeometry(0.13, 0.018, 1.22), lineMat)
      dash.position.set(0, 0.03, z)
      parent.add(dash)
    }
    for (let i = 0; i < 6; i += 1) {
      const stripe = new THREE.Mesh(new THREE.BoxGeometry(0.45, 0.015, 0.36), paintMat)
      stripe.position.set((i - 2.5) * 0.96, 0.027, roadStart + 1.02)
      parent.add(stripe)
    }
  }

  // 入口两侧的暖光柱灯。
  const bollardMat = new THREE.MeshStandardMaterial({
    color: 0x354b58,
    roughness: 0.5,
    metalness: 0.62,
  })
  const bollardLampMat = new THREE.MeshStandardMaterial({
    color: 0xffe5b5,
    emissive: 0xffb55f,
    emissiveIntensity: 2.5,
    roughness: 0.35,
  })
  const bollardGlowMat = new THREE.SpriteMaterial({
    map: glowTex,
    color: 0xffc174,
    transparent: true,
    opacity: 0.62,
    blending: THREE.AdditiveBlending,
    depthWrite: false,
  })
  const bollardBaseY = 0.05
  for (const side of [-1, 1]) {
    const x = side * Math.min(plazaW / 2 - 0.72, portalSpec.doorW / 2 + 2.38)
    const z = portalSpec.frontZ + 1.74
    const base = new THREE.Mesh(new THREE.CylinderGeometry(0.14, 0.18, 0.26, 12), bollardMat)
    base.position.set(x, bollardBaseY + 0.13, z)
    base.castShadow = true
    parent.add(base)
    const post = new THREE.Mesh(new THREE.CylinderGeometry(0.045, 0.055, 1.95, 8), bollardMat)
    post.position.set(x, bollardBaseY + 1.22, z)
    post.castShadow = true
    parent.add(post)
    const cap = new THREE.Mesh(new THREE.SphereGeometry(0.14, 12, 9), bollardLampMat)
    cap.position.set(x, bollardBaseY + 2.27, z)
    parent.add(cap)
    const glow = new THREE.Sprite(bollardGlowMat)
    glow.position.copy(cap.position)
    glow.scale.setScalar(0.95)
    parent.add(glow)
  }

  const rnd = seededRandom(20261201)
  const trunkMat = new THREE.MeshStandardMaterial({ color: 0x544b40, roughness: 0.96, metalness: 0 })
  const coniferMats = ['#2c6b63', '#377a6c', '#438273', '#28615e', '#4c8c79'].map(
    (color) => new THREE.MeshStandardMaterial({ color, roughness: 0.9, metalness: 0, flatShading: true }),
  )
  const broadleafMats = ['#3c7d6a', '#4b8c73', '#5a997a', '#337365', '#679b77'].map(
    (color) => new THREE.MeshStandardMaterial({ color, roughness: 0.9, metalness: 0, flatShading: true }),
  )
  const bushMats = ['#3e826c', '#4e9076', '#5e9b7b', '#347166'].map(
    (color) => new THREE.MeshStandardMaterial({ color, roughness: 0.92, metalness: 0, flatShading: true }),
  )

  const hole = parcel.cutHole
  const isBlocked = (x: number, z: number, extra = 0): boolean => {
    if (
      x < parcel.xMin + 2.6 + extra ||
      x > parcel.xMax - 2.6 - extra ||
      z < parcel.zMin + 2.6 + extra ||
      z > parcel.zMax - 2.6 - extra
    ) {
      return true
    }
    if (
      hole &&
      (pointInPolygon2D(x, z, hole.polygon) || distanceToPolygonEdge2D(x, z, hole.polygon) < 1.0 + extra)
    ) {
      return true
    }
    if (
      z > -2.6 &&
      z < portalSpec.frontZ + 1.6 &&
      Math.abs(x) < portalSpec.totalW / 2 + 1.1 + extra
    ) {
      return true
    }
    if (
      z > portalSpec.frontZ - 0.2 &&
      z < plazaEnd + 0.75 &&
      Math.abs(x) < plazaW / 2 + 0.8 + extra
    ) {
      return true
    }
    if (
      z > roadStart - 0.3 &&
      z < roadEnd + 0.15 &&
      Math.abs(x) < roadW / 2 + 1.0 + extra
    ) {
      return true
    }
    return false
  }

  const makeConifer = (x: number, z: number, height: number): void => {
    const tree = new THREE.Group()
    tree.name = '针叶树'
    tree.position.set(x, 0.03, z)
    tree.rotation.y = rnd() * Math.PI * 2
    const trunk = new THREE.Mesh(
      new THREE.CylinderGeometry(height * 0.034, height * 0.052, height * 0.27, 6),
      trunkMat,
    )
    trunk.position.y = height * 0.135
    trunk.castShadow = true
    trunk.receiveShadow = true
    tree.add(trunk)
    const layers = [
      { radius: 0.265, height: 0.4, y: 0.34 },
      { radius: 0.212, height: 0.35, y: 0.52 },
      { radius: 0.158, height: 0.3, y: 0.69 },
      { radius: 0.1, height: 0.26, y: 0.85 },
    ]
    layers.forEach((layer, index) => {
      const material = coniferMats[(index + Math.floor(rnd() * coniferMats.length)) % coniferMats.length]
      if (!material) return
      const crown = new THREE.Mesh(
        new THREE.ConeGeometry(height * layer.radius, height * layer.height, 7, 1),
        material,
      )
      crown.position.y = height * layer.y
      crown.rotation.y = rnd() * Math.PI * 2
      crown.castShadow = true
      crown.receiveShadow = true
      tree.add(crown)
    })
    parent.add(tree)
  }

  const makeBroadleaf = (x: number, z: number, height: number): void => {
    const tree = new THREE.Group()
    tree.name = '阔叶树'
    tree.position.set(x, 0.03, z)
    tree.rotation.y = rnd() * Math.PI * 2
    const trunk = new THREE.Mesh(
      new THREE.CylinderGeometry(height * 0.041, height * 0.064, height * 0.48, 6),
      trunkMat,
    )
    trunk.position.y = height * 0.24
    trunk.castShadow = true
    trunk.receiveShadow = true
    tree.add(trunk)
    const clusters = [
      { x: 0, y: 0.68, z: 0, scale: 1 },
      { x: -0.17, y: 0.59, z: 0.05, scale: 0.78 },
      { x: 0.16, y: 0.61, z: -0.05, scale: 0.82 },
    ]
    for (const cluster of clusters) {
      const material = broadleafMats[Math.floor(rnd() * broadleafMats.length)]
      if (!material) continue
      const canopy = new THREE.Mesh(
        new THREE.IcosahedronGeometry(height * 0.205 * cluster.scale, 1),
        material,
      )
      canopy.position.set(height * cluster.x, height * cluster.y, height * cluster.z)
      canopy.rotation.set(rnd() * 0.35, rnd() * Math.PI * 2, rnd() * 0.35)
      canopy.scale.y = 0.9
      canopy.castShadow = true
      canopy.receiveShadow = true
      tree.add(canopy)
    }
    parent.add(tree)
  }

  const treePlacements: Array<{ x: number; z: number; r: number }> = []
  const manualTrees: Array<{
    x: number
    z: number
    kind: 'conifer' | 'broadleaf'
    height: number
  }> = [
    { x: -(portalSpec.totalW / 2 + 3.05), z: 2.3, kind: 'conifer', height: 5.9 },
    { x: portalSpec.totalW / 2 + 2.75, z: 3.8, kind: 'broadleaf', height: 5.2 },
    { x: -(portalSpec.totalW / 2 + 5.15), z: 7.5, kind: 'broadleaf', height: 4.7 },
    { x: portalSpec.totalW / 2 + 4.45, z: 8.1, kind: 'conifer', height: 6.3 },
    { x: -(portalSpec.totalW / 2 + 2.9), z: -2.4, kind: 'conifer', height: 5.5 },
  ]
  for (const item of manualTrees) {
    if (isBlocked(item.x, item.z, 0.35)) continue
    if (
      treePlacements.some(
        (tree) => Math.hypot(item.x - tree.x, item.z - tree.z) < tree.r + item.height * 0.14 + 0.8,
      )
    ) {
      continue
    }
    if (item.kind === 'conifer') makeConifer(item.x, item.z, item.height)
    else makeBroadleaf(item.x, item.z, item.height)
    treePlacements.push({ x: item.x, z: item.z, r: item.height * 0.14 })
  }

  const targetTreeCount = clamp(Math.round((parcel.width * parcel.depth) / 270), 8, 19)
  let placedTrees = 0
  let treeAttempts = 0
  while (placedTrees < targetTreeCount && treeAttempts < 900) {
    treeAttempts += 1
    const x = parcel.xMin + 3.5 + rnd() * (parcel.width - 7)
    const z = parcel.zMin + 3.5 + rnd() * (parcel.depth - 7)
    if (isBlocked(x, z, 0.6)) continue
    const conifer = rnd() < 0.44
    const height = conifer ? 4.3 + rnd() * 2.4 : 3.8 + rnd() * 2.0
    const radius = height * 0.14
    if (treePlacements.some((tree) => Math.hypot(x - tree.x, z - tree.z) < tree.r + radius + 1.45)) {
      continue
    }
    if (conifer) makeConifer(x, z, height)
    else makeBroadleaf(x, z, height)
    treePlacements.push({ x, z, r: radius })
    placedTrees += 1
  }

  const bushPlacements: Array<{ x: number; z: number; r: number }> = []
  const makeBush = (x: number, z: number, size: number): void => {
    const bush = new THREE.Group()
    bush.name = '灌木'
    bush.position.set(x, 0.01, z)
    const blobs = [
      { x: -size * 0.3, y: size * 0.42, z: 0.05, scale: 0.8 },
      { x: size * 0.28, y: size * 0.36, z: -0.12, scale: 0.65 },
      { x: 0.02, y: size * 0.33, z: size * 0.3, scale: 0.55 },
    ]
    for (const blob of blobs) {
      const material = bushMats[Math.floor(rnd() * bushMats.length)]
      if (!material) continue
      const leaf = new THREE.Mesh(new THREE.IcosahedronGeometry(size * blob.scale, 1), material)
      leaf.position.set(blob.x, blob.y, blob.z)
      leaf.scale.y = 0.74
      leaf.rotation.y = rnd() * Math.PI
      leaf.castShadow = true
      leaf.receiveShadow = true
      bush.add(leaf)
    }
    parent.add(bush)
  }
  const targetBushCount = clamp(Math.round((parcel.width * parcel.depth) / 165), 14, 34)
  let bushAttempts = 0
  while (bushPlacements.length < targetBushCount && bushAttempts < 500) {
    bushAttempts += 1
    const x = parcel.xMin + 2.8 + rnd() * (parcel.width - 5.6)
    const z = parcel.zMin + 2.8 + rnd() * (parcel.depth - 5.6)
    if (isBlocked(x, z, 0.1)) continue
    if (treePlacements.some((tree) => Math.hypot(x - tree.x, z - tree.z) < tree.r + 0.6)) continue
    if (bushPlacements.some((bush) => Math.hypot(x - bush.x, z - bush.z) < bush.r + 0.85)) continue
    const size = 0.6 + rnd() * 0.55
    makeBush(x, z, size)
    bushPlacements.push({ x, z, r: size * 0.58 })
  }

  const rockMatScenery = new THREE.MeshStandardMaterial({
    color: 0x617583,
    roughness: 0.95,
    metalness: 0.02,
    flatShading: true,
  })
  const rockGeometry = new THREE.DodecahedronGeometry(0.46, 0)
  const rockCount = 15
  const rocks = new THREE.InstancedMesh(rockGeometry, rockMatScenery, rockCount)
  const rockDummy = new THREE.Object3D()
  let rockPlaced = 0
  let rockAttempts = 0
  while (rockPlaced < rockCount && rockAttempts < 260) {
    rockAttempts += 1
    const x = parcel.xMin + 3.2 + rnd() * (parcel.width - 6.4)
    const z = parcel.zMin + 3.2 + rnd() * (parcel.depth - 6.4)
    if (isBlocked(x, z, 0.1)) continue
    if (treePlacements.some((tree) => Math.hypot(x - tree.x, z - tree.z) < tree.r + 0.35)) continue
    const scale = 0.5 + rnd() * 0.95
    rockDummy.position.set(x, 0.02 + 0.22 * scale, z)
    rockDummy.rotation.set(rnd() * 0.5, rnd() * Math.PI * 2, rnd() * 0.35)
    rockDummy.scale.set(scale * (0.8 + rnd() * 0.4), scale * (0.55 + rnd() * 0.3), scale)
    rockDummy.updateMatrix()
    rocks.setMatrixAt(rockPlaced, rockDummy.matrix)
    rockPlaced += 1
  }
  rocks.count = rockPlaced
  rocks.instanceMatrix.needsUpdate = true
  rocks.name = '散置景石'
  rocks.castShadow = true
  rocks.receiveShadow = true
  parent.add(rocks)

  const tuftMat = new THREE.MeshStandardMaterial({
    color: 0x78a587,
    roughness: 0.96,
    metalness: 0,
    side: THREE.DoubleSide,
  })
  const tuftCount = 180
  const tufts = new THREE.InstancedMesh(new THREE.ConeGeometry(0.11, 0.52, 4, 1), tuftMat, tuftCount)
  const tuftDummy = new THREE.Object3D()
  let tuftPlaced = 0
  let tuftAttempts = 0
  while (tuftPlaced < tuftCount && tuftAttempts < 900) {
    tuftAttempts += 1
    const x = parcel.xMin + 2.4 + rnd() * (parcel.width - 4.8)
    const z = parcel.zMin + 2.4 + rnd() * (parcel.depth - 4.8)
    if (isBlocked(x, z, 0.05)) continue
    const scale = 0.62 + rnd() * 0.85
    tuftDummy.position.set(x, 0.03 + 0.26 * scale, z)
    tuftDummy.rotation.set(0, rnd() * Math.PI * 2, (rnd() - 0.5) * 0.25)
    tuftDummy.scale.set(scale * (0.75 + rnd() * 0.5), scale, scale)
    tuftDummy.updateMatrix()
    tufts.setMatrixAt(tuftPlaced, tuftDummy.matrix)
    tuftPlaced += 1
  }
  tufts.count = tuftPlaced
  tufts.instanceMatrix.needsUpdate = true
  tufts.name = '草丛'
  tufts.receiveShadow = true
  parent.add(tufts)
}

// ---------------------------------------------------------------------------
// 场景辅助：测量网格、微尘与灯光
// ---------------------------------------------------------------------------

function buildHelpers(
  parent: THREE.Group,
  helpers: THREE.Group,
  parcel: ParcelSpec,
  glowTex: THREE.Texture,
  portalTopY: number,
): void {
  parent.add(helpers)
  const lowestY = undergroundBounds.isEmpty()
    ? -parcel.thickness
    : Math.min(-parcel.thickness, undergroundBounds.min.y)
  const gridY = lowestY - 2.3
  const gridSize = Math.ceil((Math.max(parcel.width, parcel.depth) * 1.62) / 10) * 10
  const divisions = clamp(Math.round(gridSize / 4.2), 20, 72)
  const grid = new THREE.GridHelper(gridSize, divisions, 0x4c8fa8, 0x244b60)
  grid.position.set((parcel.xMin + parcel.xMax) / 2, gridY, (parcel.zMin + parcel.zMax) / 2)
  const gridMaterial = grid.material as THREE.LineBasicMaterial
  gridMaterial.transparent = true
  gridMaterial.opacity = 0.18
  gridMaterial.depthWrite = false
  grid.name = '测量基准网格'
  helpers.add(grid)

  const rnd = seededRandom(8051)
  const dustPositions: number[] = []
  for (let i = 0; i < 46; i += 1) {
    dustPositions.push(
      parcel.xMin - 3 + rnd() * (parcel.width + 6),
      -parcel.thickness + rnd() * (portalTopY + parcel.thickness + 7),
      parcel.zMin - 3 + rnd() * (parcel.depth + 6),
    )
  }
  const dustGeometry = new THREE.BufferGeometry()
  dustGeometry.setAttribute('position', new THREE.Float32BufferAttribute(dustPositions, 3))
  const dustMaterial = new THREE.PointsMaterial({
    color: 0x9ad9ea,
    size: 0.3,
    map: glowTex,
    transparent: true,
    opacity: 0.34,
    depthWrite: false,
    blending: THREE.AdditiveBlending,
    sizeAttenuation: true,
    toneMapped: false,
  })
  const dust = new THREE.Points(dustGeometry, dustMaterial)
  dust.name = '空气微尘'
  helpers.add(dust)
}

function setupLights(): void {
  hemiLight = new THREE.HemisphereLight(0xc8ebff, 0x091b29, 1.55)
  scene.add(hemiLight)

  keyLight = new THREE.DirectionalLight(0xe7f3ff, 2.55)
  keyLight.name = '主光-冷白'
  keyLight.castShadow = true
  keyLight.shadow.mapSize.set(2048, 2048)
  keyLight.shadow.bias = -0.00025
  scene.add(keyLight)
  scene.add(keyLight.target)

  fillLight = new THREE.DirectionalLight(0x6dbbd9, 0.95)
  fillLight.name = '辅光-青蓝'
  scene.add(fillLight)
  scene.add(fillLight.target)
}

function updateLights(center: THREE.Vector3, radius: number): void {
  if (!hemiLight || !keyLight || !fillLight) return
  keyLight.position.copy(center).addScaledVector(KEY_LIGHT_DIR, radius * 1.9)
  keyLight.target.position.copy(center)
  keyLight.target.updateMatrixWorld()
  keyLight.shadow.camera.left = -radius * 1.08
  keyLight.shadow.camera.right = radius * 1.08
  keyLight.shadow.camera.top = radius * 1.08
  keyLight.shadow.camera.bottom = -radius * 1.08
  keyLight.shadow.camera.near = Math.max(0.2, radius * 0.3)
  keyLight.shadow.camera.far = radius * 5.8
  keyLight.shadow.camera.updateProjectionMatrix()
  keyLight.shadow.normalBias = Math.max(0.025, radius * 0.0009)

  fillLight.position.copy(center).addScaledVector(FILL_LIGHT_DIR, radius * 1.6)
  fillLight.target.position.copy(center)
  fillLight.target.updateMatrixWorld()
  hemiLight.intensity = 1.55
}

// ---------------------------------------------------------------------------
// 资源回收与场景重建
// ---------------------------------------------------------------------------

function disposeObjectTree(root: THREE.Object3D): void {
  root.traverse((node) => {
    const renderable = node as THREE.Object3D & {
      geometry?: { dispose?: () => void }
      material?: THREE.Material | THREE.Material[]
    }
    renderable.geometry?.dispose?.()
    const material = renderable.material
    if (!material) return
    const materials = Array.isArray(material) ? material : [material]
    for (const item of materials) {
      const values = Object.values(item as unknown as Record<string, unknown>)
      for (const value of values) {
        if (value && typeof value === 'object' && (value as { isTexture?: boolean }).isTexture) {
          ;(value as THREE.Texture).dispose()
        }
      }
      item.dispose()
    }
  })
}

function disposeWorld(): void {
  if (currentWorld) {
    scene.remove(currentWorld)
    disposeObjectTree(currentWorld)
    currentWorld = null
  }
  if (renderer) renderer.renderLists.dispose()
  pickables = []
  routeRuntimes = []
  sectionRuntimes = []
  tempRuntimes = []
  portalRuntime = null
  slabMaterials = []
  slabMeshes = []
  groundLid = null
  undergroundBounds.makeEmpty()
  xrayFocus = false
  labelDefs.value = []
  terrainGroup = null
  undergroundGroup = null
  thermalGroup = null
  helpersGroup = null
}

function rebuildScene(): void {
  if (!renderer || !mounted) return
  disposeWorld()
  const data = normalizeData(props.data)
  normalized.value = data
  localPicked.value = ''

  const root = new THREE.Group()
  root.name = '矿井三维场景根节点'
  currentWorld = root
  scene.add(root)
  terrainGroup = new THREE.Group()
  terrainGroup.name = '地面图层'
  root.add(terrainGroup)
  undergroundGroup = new THREE.Group()
  undergroundGroup.name = '地下图层'
  root.add(undergroundGroup)
  thermalGroup = new THREE.Group()
  thermalGroup.name = '测温点图层'
  root.add(thermalGroup)
  helpersGroup = new THREE.Group()
  helpersGroup.name = '测量辅助图层'
  root.add(helpersGroup)

  if (!data.hasData) {
    siteBox = new THREE.Box3(new THREE.Vector3(-26, -4, -30), new THREE.Vector3(26, 9, 22))
    siteRadius = siteBox.getBoundingSphere(new THREE.Sphere()).radius
    updateLights(new THREE.Vector3(0, -1, -4), siteRadius)
    if (controls) {
      controls.minDistance = 1
      controls.maxDistance = 160
    }
    applyVisibility()
    syncHighlights()
    labelsDirty = true
    cameraInitialized = false
    sceneReady = true
    return
  }

  const glowTex = makeGlowTexture()
  const routeBuild = buildRoutes(data, undergroundGroup, glowTex)
  routeRuntimes = routeBuild.routes
  undergroundBounds.copy(routeBuild.bounds)
  const mainRoute = routeRuntimes.find((item) => item.id === 'R1') ?? routeRuntimes[0] ?? null
  const parcel = computeParcelSpec(data, mainRoute)
  const portalSpec = computePortalSpec(mainRoute)

  portalRuntime = buildPortal(terrainGroup, portalSpec, glowTex)
  const sectionBounds = buildSections(data, undergroundGroup, glowTex)
  if (!sectionBounds.isEmpty()) undergroundBounds.union(sectionBounds)
  buildTemps(data, thermalGroup, glowTex)
  buildGround(terrainGroup, parcel, portalSpec, glowTex)
  buildHelpers(root, helpersGroup, parcel, glowTex, portalSpec.topY)

  const defs: LabelDef[] = [
    {
      id: 'portal',
      kind: 'portal',
      text: '地面拱门',
      activeText: '地面拱门 · 矿井入口',
      anchor: portalRuntime.anchor.clone(),
      color: '#d8edf4',
      priority: 88,
    },
  ]
  for (const route of routeRuntimes) {
    const rawRoute = data.routes.find((item) => item.id === route.id)
    defs.push({
      id: route.id,
      kind: 'route',
      text: `${route.id} ${route.name}`,
      activeText: `${route.id} ${route.name} · 水平长约 ${fmtMetric(rawRoute?.planLength ?? route.planLength, 1)} 米`,
      anchor: route.anchor.clone(),
      color: route.colorHex,
      priority: 82,
    })
  }
  for (const section of sectionRuntimes) {
    const route = routeRuntimes.find((item) => item.id === section.routeId)
    defs.push({
      id: section.id,
      kind: 'section',
      text: `${section.id} · ${fmtMetric(section.sValue, 0)}米`,
      activeText: `${section.id} · ${fmtMetric(section.width, 1)}×${fmtMetric(section.height, 1)}米`,
      anchor: section.anchor.clone(),
      color: route?.colorHex ?? '#a5e8f2',
      priority: 64,
    })
  }
  for (const temp of tempRuntimes) {
    const tempText = temp.temp === null ? '暂无温度' : `${fmtMetric(temp.temp, 1)}℃`
    defs.push({
      id: temp.id,
      kind: 'temp',
      text: `${temp.id} ${fmtMetric(temp.temp, 1)}℃`,
      activeText: `${temp.id} ${temp.name} · ${tempText} · ${temp.abnormal ? '异常' : '正常'}`,
      anchor: temp.anchor.clone(),
      color: temp.abnormal ? TEMP_HOT_CSS : TEMP_NORMAL_CSS,
      priority: temp.abnormal ? 78 : 48,
    })
  }
  labelDefs.value = defs

  siteBox = new THREE.Box3(
    new THREE.Vector3(parcel.xMin, -parcel.thickness - 0.1, parcel.zMin),
    new THREE.Vector3(parcel.xMax, portalSpec.topY + 0.85, parcel.zMax),
  )
  if (!undergroundBounds.isEmpty()) siteBox.union(undergroundBounds)
  const siteCenter = siteBox.getCenter(new THREE.Vector3())
  siteRadius = Math.max(8, siteBox.getBoundingSphere(new THREE.Sphere()).radius)
  updateLights(siteCenter, siteRadius)
  if (controls) {
    controls.minDistance = Math.max(0.65, siteRadius * 0.011)
    controls.maxDistance = Math.max(120, siteRadius * 7.2)
  }
  applyVisibility()
  syncHighlights()
  labelsDirty = true
  cameraInitialized = false
  sceneReady = true
}

// ---------------------------------------------------------------------------
// 图层显隐、材质高亮与定位镜头
// ---------------------------------------------------------------------------

function applyVisibility(): void {
  const mode = viewMode.value
  const xray = mode === 'panorama' && xrayFocus
  xrayMode.value = xray
  if (terrainGroup) terrainGroup.visible = mode !== 'underground' && !xray
  if (undergroundGroup) undergroundGroup.visible = mode !== 'ground'
  if (thermalGroup) thermalGroup.visible = !xray
  if (helpersGroup) helpersGroup.visible = mode !== 'ground'

  const groundSolid = mode === 'ground'
  for (const layer of slabMaterials) {
    layer.material.transparent = !groundSolid
    layer.material.opacity = groundSolid ? layer.solidOpacity : layer.glassOpacity
    layer.material.depthWrite = groundSolid
    layer.material.needsUpdate = true
  }
  for (const mesh of slabMeshes) {
    mesh.renderOrder = groundSolid ? 0 : mesh.userData.isSoil ? 7 : 6
  }
  if (groundLid) groundLid.visible = groundSolid && !xray
  if (portalRuntime) portalRuntime.occluder.visible = groundSolid && !xray
  labelsDirty = true
}

function syncHighlights(): void {
  const active = new Set(effectiveTargets.value)
  const mode = viewMode.value
  const showUnderground = undergroundGroup?.visible ?? mode !== 'ground'
  const showGround = terrainGroup?.visible ?? mode !== 'underground'

  for (const route of routeRuntimes) {
    const on = active.has(route.id)
    route.outerMat.opacity = on ? 0.7 : mode === 'panorama' ? 0.48 : 0.54
    route.outerMat.emissiveIntensity = on ? 1.3 : mode === 'panorama' ? 0.82 : 0.52
    route.innerMat.opacity = on ? 0.46 : mode === 'panorama' ? 0.3 : 0.34
    route.ribMat.color.setHex(on ? 0xffd898 : 0x86aabe)
    route.ribMat.emissive.set(on ? ACTIVE_CSS : route.colorHex)
    route.ribMat.emissiveIntensity = on ? 0.98 : 0.34
    route.floorMat.emissive.setHex(on ? ACTIVE_COLOR : 0x000000)
    route.floorMat.emissiveIntensity = on ? 0.2 : 0
    route.highlightMat.opacity = 0.86
    route.highlightGroup.visible = on && showUnderground
  }

  for (const section of sectionRuntimes) {
    const on = active.has(section.id)
    section.active = on
    section.lineMat.color.copy(on ? colorActive : section.baseColor)
    section.lineMat.opacity = on ? 1 : 0.72
    section.glowLine.visible = on
    section.glowMat.opacity = 0.86
    section.glowTube.visible = on
    section.glowTubeMat.opacity = 0.9
    section.fillMat.color.copy(on ? colorActive : section.baseColor)
    section.fillMat.opacity = on ? 0.2 : 0.045
    section.haloMat.color.copy(on ? colorActive : section.baseColor)
    section.haloMat.opacity = on ? 0.95 : 0.42
    section.halo.scale.setScalar(section.haloBase)
  }

  for (const temp of tempRuntimes) {
    const on = active.has(temp.id)
    temp.group.visible = mode !== 'underground' || on
    const baseColor = temp.abnormal ? colorHot : colorCool
    const shownColor = on ? colorActive : baseColor
    temp.active = on
    temp.coreMat.depthTest = !on
    temp.coreMat.depthWrite = !on
    temp.wireMat.depthTest = !on
    temp.haloMat.depthTest = !on
    temp.core.renderOrder = on ? 12 : 0
    temp.wire.renderOrder = on ? 13 : 0
    temp.halo.renderOrder = on ? 14 : 9
    temp.coreMat.color.copy(shownColor)
    temp.coreMat.emissive.copy(shownColor)
    temp.coreMat.emissiveIntensity = on ? 2.65 : temp.abnormal ? 1.65 : 0.9
    temp.wireMat.color.copy(shownColor)
    temp.wireMat.opacity = on ? 0.95 : 0.46
    temp.haloMat.color.copy(shownColor)
    temp.haloMat.opacity = on ? 0.98 : temp.abnormal ? 0.62 : 0.42
    temp.halo.scale.setScalar(temp.haloBase)
  }

  if (portalRuntime) {
    const on = active.has('portal')
    portalRuntime.active = on
    portalRuntime.facadeMat.emissive.setHex(on ? 0x5c3d16 : 0x000000)
    portalRuntime.facadeMat.emissiveIntensity = on ? 0.6 : 0
    portalRuntime.ringMat.emissive.setHex(on ? 0x5c3d16 : 0x000000)
    portalRuntime.ringMat.emissiveIntensity = on ? 0.55 : 0
    portalRuntime.highlightGroup.visible = on && showGround
    portalRuntime.halo.scale.setScalar(portalRuntime.haloBase)
    portalRuntime.haloMat.opacity = 0.5
  }
  labelsDirty = true
}

function animateDynamics(time: number): void {
  for (const temp of tempRuntimes) {
    temp.wire.rotation.y = time * (temp.abnormal ? 0.55 : 0.38) + temp.phase
    temp.wire.rotation.x = Math.sin(time * 0.45 + temp.phase) * 0.22
    const pulse = temp.active
      ? 1 + 0.16 * Math.sin(time * 3.4 + temp.phase)
      : temp.abnormal
        ? 1.045 + 0.045 * Math.sin(time * 2.1 + temp.phase)
        : 1 + 0.03 * Math.sin(time * 1.6 + temp.phase)
    temp.halo.scale.setScalar(temp.haloBase * pulse)
  }
  for (const section of sectionRuntimes) {
    if (!section.active) continue
    const wave = 0.5 + 0.5 * Math.sin(time * 3.8)
    section.halo.scale.setScalar(section.haloBase * (1 + 0.07 * Math.sin(time * 3.8)))
    section.glowMat.opacity = 0.62 + 0.3 * wave
    section.glowTubeMat.opacity = 0.72 + 0.24 * wave
    section.haloMat.opacity = 0.74 + 0.2 * wave
  }
  for (const route of routeRuntimes) {
    if (!route.highlightGroup.visible) continue
    route.highlightMat.opacity = 0.74 + 0.2 * (0.5 + 0.5 * Math.sin(time * 3.1))
  }
  if (portalRuntime && portalRuntime.highlightGroup.visible) {
    const wave = 0.5 + 0.5 * Math.sin(time * 2.9)
    portalRuntime.halo.scale.setScalar(portalRuntime.haloBase * (1 + 0.055 * Math.sin(time * 2.9)))
    portalRuntime.haloMat.opacity = 0.4 + 0.24 * wave
  }
}

function computeFitDistance(
  box: THREE.Box3,
  target: THREE.Vector3,
  direction: THREE.Vector3,
  marginX: number,
  marginY: number,
): number {
  const corners: THREE.Vector3[] = []
  for (const x of [box.min.x, box.max.x]) {
    for (const y of [box.min.y, box.max.y]) {
      for (const z of [box.min.z, box.max.z]) {
        corners.push(new THREE.Vector3(x, y, z))
      }
    }
  }
  const radius = Math.max(0.5, box.getBoundingSphere(new THREE.Sphere()).radius)
  const high = radius * 14 + 8
  fitCamera.fov = camera.fov
  fitCamera.aspect = camera.aspect
  fitCamera.up.copy(camera.up)
  const projected = new THREE.Vector3()
  let left = 0.02
  let right = high
  for (let i = 0; i < 26; i += 1) {
    const mid = (left + right) / 2
    fitCamera.position.copy(target).addScaledVector(direction, mid)
    fitCamera.near = Math.max(0.02, mid / 1400)
    fitCamera.far = high * 24 + radius * 60
    fitCamera.updateProjectionMatrix()
    fitCamera.lookAt(target)
    fitCamera.updateMatrixWorld(true)
    let fits = true
    for (const corner of corners) {
      projected.copy(corner).project(fitCamera)
      if (
        projected.z < -1 ||
        projected.z > 1 ||
        Math.abs(projected.x) > marginX ||
        Math.abs(projected.y) > marginY
      ) {
        fits = false
        break
      }
    }
    if (fits) right = mid
    else left = mid
  }
  return right * 1.022
}

function applyCameraFocus(
  box: THREE.Box3,
  direction: THREE.Vector3,
  marginX: number,
  marginY: number,
  animate: boolean,
): void {
  if (!controls || box.isEmpty()) return
  const target = box.getCenter(new THREE.Vector3())
  const dir = direction.clone().normalize()
  const distance = computeFitDistance(box, target, dir, marginX, marginY)
  const goalPosition = target.clone().addScaledVector(dir, distance)
  camera.near = Math.max(0.055, distance / 650)
  camera.far = Math.max(2200, distance * 28 + siteRadius * 14)
  camera.updateProjectionMatrix()
  cameraInitialized = true
  hasUserNavigated = false
  if (!animate || reducedMotion) {
    camera.position.copy(goalPosition)
    controls.target.copy(target)
    camera.lookAt(target)
    controls.update()
    cameraTween = null
    labelsDirty = true
    return
  }
  cameraTween = {
    fromPos: camera.position.clone(),
    fromTarget: controls.target.clone(),
    toPos: goalPosition,
    toTarget: target,
    start: performance.now(),
    duration: 820,
  }
}

function fitViewOnly(animate: boolean): void {
  lastCameraRequest = 'view'
  if (xrayFocus) {
    xrayFocus = false
    applyVisibility()
    syncHighlights()
  }
  const mode = viewMode.value
  const compact = isCompact.value
  let box = siteBox.clone()
  let dir = PANORAMA_DIR.clone()
  let marginX = compact ? 0.9 : 0.79
  let marginY = compact ? 0.88 : 0.82
  if (mode === 'ground' && portalRuntime) {
    box = portalRuntime.spec.groundFocusBox.clone()
    dir = GROUND_DIR.clone()
    marginX = compact ? 0.9 : 0.76
    marginY = compact ? 0.85 : 0.81
  } else if (mode === 'underground' && !undergroundBounds.isEmpty()) {
    box = undergroundBounds.clone()
    dir = UNDERGROUND_DIR.clone()
    marginX = compact ? 0.9 : 0.8
    marginY = compact ? 0.87 : 0.83
  }
  applyCameraFocus(box, dir, marginX, marginY, animate)
}

function findEntityVisible(id: string): boolean {
  if (id === 'portal') return Boolean(terrainGroup?.visible && portalRuntime)
  if (sectionRuntimes.some((item) => item.id === id)) return Boolean(undergroundGroup?.visible)
  if (routeRuntimes.some((item) => item.id === id)) return Boolean(undergroundGroup?.visible)
  if (tempRuntimes.some((item) => item.id === id)) {
    return (
      Boolean(thermalGroup?.visible) &&
      (viewMode.value !== 'underground' || effectiveTargets.value.includes(id))
    )
  }
  return false
}

function computeTargetFocus(
  ids: string[],
): { box: THREE.Box3; direction: THREE.Vector3 } | null {
  const box = new THREE.Box3()
  let singleDir: THREE.Vector3 | null = null
  let singleSection: SectionRuntime | null = null
  let included = 0
  let tempCount = 0
  let portalCount = 0
  let sectionCount = 0
  let routeCount = 0
  for (const id of ids) {
    if (!findEntityVisible(id)) continue
    if (id === 'portal' && portalRuntime) {
      box.union(portalRuntime.focusBox)
      included += 1
      portalCount += 1
      if (ids.length === 1) singleDir = portalRuntime.focusDir.clone()
      continue
    }
    const section = sectionRuntimes.find((item) => item.id === id)
    if (section) {
      box.union(section.focusBox)
      included += 1
      sectionCount += 1
      if (ids.length === 1) {
        singleDir = section.focusDir.clone()
        singleSection = section
      }
      continue
    }
    const route = routeRuntimes.find((item) => item.id === id)
    if (route) {
      box.union(route.focusBox)
      included += 1
      routeCount += 1
      continue
    }
    const temp = tempRuntimes.find((item) => item.id === id)
    if (temp) {
      box.union(temp.focusBox)
      included += 1
      tempCount += 1
      if (ids.length === 1) singleDir = TEMP_DIR.clone()
    }
  }
  if (included === 0 || box.isEmpty()) return null
  let direction = singleDir ?? PANORAMA_DIR.clone()
  if (ids.length > 1) {
    if (sectionCount === 0 && routeCount === 0 && tempCount > 0) {
      direction = portalCount > 0 ? PORTAL_DIR.clone() : TEMP_DIR.clone()
    }
  }
  if (singleSection && direction.y < 0.29) {
    direction = direction.clone()
    direction.y = 0.29
    direction.normalize()
  }
  return { box, direction }
}

function focusTargetsOrView(animate: boolean): void {
  lastCameraRequest = 'targets'
  const ids = visibleTargetIds.value
  const nextXray =
    viewMode.value === 'panorama' &&
    ids.length > 0 &&
    ids.every(
      (id) =>
        sectionRuntimes.some((section) => section.id === id) ||
        routeRuntimes.some((route) => route.id === id),
    )
  if (nextXray !== xrayFocus) {
    xrayFocus = nextXray
    applyVisibility()
    syncHighlights()
  }
  const focus = computeTargetFocus(ids)
  if (focus) {
    const compact = isCompact.value
    applyCameraFocus(
      focus.box,
      focus.direction,
      compact ? 0.9 : 0.83,
      compact ? 0.84 : 0.8,
      animate,
    )
    return
  }
  fitViewOnly(animate)
}

function scheduleFocus(kind: FocusKind, animate = true): void {
  pendingFocus = kind
  pendingFocusAnimate = animate
  if (focusQueued) return
  focusQueued = true
  queueMicrotask(() => {
    focusQueued = false
    if (!mounted) {
      pendingFocus = null
      return
    }
    const queued = pendingFocus
    pendingFocus = null
    if (!queued || !renderer || !hasValidSize) return
    if (queued === 'targets') focusTargetsOrView(pendingFocusAnimate)
    else fitViewOnly(pendingFocusAnimate)
  })
}

// ---------------------------------------------------------------------------
// 中文标签避让、悬浮提示与指北针
// ---------------------------------------------------------------------------

interface ScreenRect {
  left: number
  top: number
  right: number
  bottom: number
}

function labelVisibleInView(label: LabelDef): boolean {
  const mode = viewMode.value
  if (label.kind === 'portal') return mode !== 'underground'
  if (label.kind === 'route' || label.kind === 'section') return mode !== 'ground'
  return true
}

function rectsOverlap(a: ScreenRect, b: ScreenRect, padding: number): boolean {
  return !(
    a.right + padding <= b.left ||
    b.right + padding <= a.left ||
    a.bottom + padding <= b.top ||
    b.bottom + padding <= a.top
  )
}

function layoutLabels(): void {
  labelsDirty = false
  const root = rootRef.value
  if (!root) return
  const width = stageSize.width
  const height = stageSize.height
  if (width < 2 || height < 2) return
  const rootRect = root.getBoundingClientRect()

  const blockers: ScreenRect[] = []
  root.querySelectorAll<HTMLElement>('[data-ui-block]').forEach((element) => {
    const style = window.getComputedStyle(element)
    if (style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) return
    const rect = element.getBoundingClientRect()
    if (rect.width < 1 || rect.height < 1) return
    blockers.push({
      left: rect.left - rootRect.left - 7,
      top: rect.top - rootRect.top - 7,
      right: rect.right - rootRect.left + 7,
      bottom: rect.bottom - rootRect.top + 7,
    })
  })

  const elements = new Map<string, HTMLElement>()
  root.querySelectorAll<HTMLElement>('[data-mine-label]').forEach((element) => {
    const id = element.dataset.mineLabel
    if (id) elements.set(id, element)
    element.style.display = 'none'
    element.style.visibility = 'hidden'
  })

  const active = new Set(effectiveTargets.value)
  const candidates = labelDefs.value
    .filter(
      (label) =>
        labelVisibleInView(label) &&
        (active.has(label.id) || findEntityVisible(label.id)) &&
        (label.kind !== 'temp' || active.has(label.id) || label.priority >= 70),
    )
    .slice()
    .sort((a, b) => {
      const activeDelta = Number(active.has(b.id)) - Number(active.has(a.id))
      if (activeDelta !== 0) return activeDelta
      if (b.priority !== a.priority) return b.priority - a.priority
      return a.id.localeCompare(b.id)
    })

  const placed: ScreenRect[] = []
  const maxVisible = isCompact.value ? 6 : 12
  const insetTop = isCompact.value ? 50 : 54
  const insetBottom = isCompact.value ? 60 : 48
  const projected = new THREE.Vector3()
  let shown = 0
  let inactiveTempShown = 0
  const inactiveTempLimit = active.has('portal') ? 0 : viewMode.value === 'ground' ? 1 : 2

  for (const label of candidates) {
    if (shown >= maxVisible) break
    if (label.kind === 'temp' && !active.has(label.id) && inactiveTempShown >= inactiveTempLimit) {
      continue
    }
    const element = elements.get(label.id)
    if (!element) continue
    projected.copy(label.anchor).project(camera)
    if (projected.z < -1 || projected.z > 1) continue
    const screenX = (projected.x * 0.5 + 0.5) * width
    const screenY = (-projected.y * 0.5 + 0.5) * height
    if (screenX < -18 || screenX > width + 18 || screenY < -18 || screenY > height + 18) continue

    element.style.display = 'block'
    element.style.visibility = 'hidden'
    const boxWidth =
      element.offsetWidth || Math.max(52, Math.min(232, displayLabelText(label).length * 12 + 30))
    const boxHeight = element.offsetHeight || 27
    const aboveTop = screenY - 14 - boxHeight
    const placements = [
      { left: screenX - boxWidth / 2, top: aboveTop, placement: 'above' },
      { left: screenX + 7, top: aboveTop, placement: 'above' },
      { left: screenX - boxWidth - 7, top: aboveTop, placement: 'above' },
      { left: screenX - boxWidth / 2, top: aboveTop - 31, placement: 'above' },
      { left: screenX - boxWidth / 2, top: screenY + 16, placement: 'below' },
    ]
    let chosen: { left: number; top: number; placement: string; rect: ScreenRect } | null = null
    for (const option of placements) {
      const rect: ScreenRect = {
        left: option.left,
        top: option.top,
        right: option.left + boxWidth,
        bottom: option.top + boxHeight,
      }
      if (
        rect.left < 8 ||
        rect.right > width - 8 ||
        rect.top < insetTop ||
        rect.bottom > height - insetBottom
      ) {
        continue
      }
      if (blockers.some((blocker) => rectsOverlap(rect, blocker, 0))) continue
      if (placed.some((other) => rectsOverlap(rect, other, 5))) continue
      chosen = { ...option, rect }
      break
    }
    if (!chosen) {
      element.style.display = 'none'
      element.style.visibility = 'hidden'
      continue
    }
    element.style.left = `${chosen.left.toFixed(1)}px`
    element.style.top = `${chosen.top.toFixed(1)}px`
    element.dataset.placement = chosen.placement
    element.style.setProperty('--stem-x', `${clamp(screenX - chosen.left, 10, boxWidth - 10).toFixed(1)}px`)
    element.style.visibility = 'visible'
    placed.push(chosen.rect)
    shown += 1
    if (label.kind === 'temp' && !active.has(label.id)) inactiveTempShown += 1
  }
}

const compassInverse = new THREE.Quaternion()
const compassDirection = new THREE.Vector3()

function updateCompass(): void {
  const needle = compassNeedleRef.value
  if (!needle) return
  compassInverse.copy(camera.quaternion).invert()
  compassDirection.set(0, 0, -1).applyQuaternion(compassInverse)
  const angle = Math.atan2(compassDirection.x, compassDirection.y) * (180 / Math.PI)
  needle.style.transform = `rotate(${angle.toFixed(1)}deg)`
}

// ---------------------------------------------------------------------------
// 指针拾取、点击选择与视角复位
// ---------------------------------------------------------------------------

function pickFromEvent(event: PointerEvent): string | null {
  const canvas = canvasRef.value
  if (!canvas) return null
  const rect = canvas.getBoundingClientRect()
  if (rect.width < 1 || rect.height < 1) return null
  pointerNdc.x = ((event.clientX - rect.left) / rect.width) * 2 - 1
  pointerNdc.y = -((event.clientY - rect.top) / rect.height) * 2 + 1
  raycaster.setFromCamera(pointerNdc, camera)
  const hits = raycaster.intersectObjects(pickables, false)
  const routeIds = new Set(routeRuntimes.map((route) => route.id))
  let fallback: string | null = null
  for (const hit of hits) {
    const id = hit.object.userData.pickId
    if (hit.object === portalRuntime?.occluder) {
      if (portalRuntime.occluder.visible) return 'portal'
      continue
    }
    if (typeof id !== 'string' || !findEntityVisible(id)) continue
    // 断面与测温点优先于其半透明外壳与巷道体，避免标记被大面遮挡。
    if (id !== 'portal' && !routeIds.has(id)) return id
    if (!fallback) fallback = id
  }
  return fallback
}

function chooseTarget(id: string): void {
  if (!id) return
  localPicked.value = id
  syncHighlights()
  labelsDirty = true
  scheduleFocus('targets', true)
  emit('select', id)
}

function onCanvasPointerDown(event: PointerEvent): void {
  if (event.button !== 0) return
  pointerStart = { x: event.clientX, y: event.clientY, id: event.pointerId, button: event.button }
}

function onCanvasPointerUp(event: PointerEvent): void {
  const start = pointerStart
  pointerStart = null
  if (!start || start.id !== event.pointerId || event.button !== 0) return
  if (Math.hypot(event.clientX - start.x, event.clientY - start.y) > 6) return
  const id = pickFromEvent(event)
  if (id) chooseTarget(id)
}

function onCanvasPointerMove(event: PointerEvent): void {
  const canvas = canvasRef.value
  if (!canvas || event.pointerType !== 'mouse' || event.buttons !== 0) return
  const id = pickFromEvent(event)
  canvas.style.cursor = id ? 'pointer' : 'grab'
}

function onCanvasPointerLeave(): void {
  if (canvasRef.value) canvasRef.value.style.cursor = 'grab'
}

function resetView(): void {
  localPicked.value = ''
  syncHighlights()
  labelsDirty = true
  lastCameraRequest = 'view'
  if (sceneReady && hasValidSize) fitViewOnly(true)
}

function handleControlsStart(): void {
  cameraTween = null
  hasUserNavigated = true
}

function handleControlsChange(): void {
  labelsDirty = true
}

// ---------------------------------------------------------------------------
// 尺寸响应、渲染循环与生命周期
// ---------------------------------------------------------------------------

function resizeRenderer(): void {
  const root = rootRef.value
  const canvas = canvasRef.value
  if (!root || !canvas || !renderer) return
  const rect = root.getBoundingClientRect()
  const width = Math.max(1, Math.round(rect.width))
  const height = Math.max(1, Math.round(rect.height))
  if (width < 2 || height < 2) {
    hasValidSize = false
    return
  }
  stageSize.width = width
  stageSize.height = height
  isCompact.value = width < 760
  isNarrow.value = width < 540
  const pixelRatio = Math.min(window.devicePixelRatio || 1, width < 640 ? 1.5 : 1.75)
  renderer.setPixelRatio(pixelRatio)
  renderer.setSize(width, height, false)
  camera.aspect = width / height
  camera.updateProjectionMatrix()
  hasValidSize = true
  labelsDirty = true
  if (sceneReady && cameraInitialized && !hasUserNavigated) {
    if (lastCameraRequest === 'targets') focusTargetsOrView(false)
    else fitViewOnly(false)
  }
}

function renderFrame(now: number): void {
  rafId = requestAnimationFrame(renderFrame)
  if (!renderer || !controls) return
  const time = now * 0.001
  if (cameraTween) {
    const raw = clamp((now - cameraTween.start) / Math.max(1, cameraTween.duration), 0, 1)
    const eased = raw < 0.5 ? 4 * raw * raw * raw : 1 - Math.pow(-2 * raw + 2, 3) / 2
    camera.position.lerpVectors(cameraTween.fromPos, cameraTween.toPos, eased)
    controls.target.lerpVectors(cameraTween.fromTarget, cameraTween.toTarget, eased)
    camera.lookAt(controls.target)
    camera.updateMatrixWorld(true)
    if (raw >= 1) {
      cameraTween = null
      controls.update()
    }
    labelsDirty = true
  } else {
    controls.update()
  }
  animateDynamics(time)
  updateCompass()
  if (labelsDirty) layoutLabels()
  renderer.render(scene, camera)
}

let lastPropsView = props.view
let lastPropsTargets = sanitizeTargets(props.targets)

watch(
  () => props.data,
  () => {
    if (!mounted) return
    rebuildScene()
    scheduleFocus('targets', true)
  },
  { deep: true },
)

watch(
  [() => props.view, () => props.targets],
  ([nextView, nextTargets]) => {
    if (!mounted) return
    const snapshot = sanitizeTargets(nextTargets)
    const viewChanged = nextView !== lastPropsView
    const targetsChanged = !sameStringArray(snapshot, lastPropsTargets)
    lastPropsView = nextView
    lastPropsTargets = snapshot
    if (!viewChanged && !targetsChanged) return
    const previousLocal = localPicked.value
    const echoFromParent =
      Boolean(previousLocal) &&
      !viewChanged &&
      snapshot.length === 1 &&
      snapshot[0] === previousLocal
    if (viewChanged || (targetsChanged && !echoFromParent)) localPicked.value = ''
    applyVisibility()
    syncHighlights()
    labelsDirty = true
    if (targetsChanged && !echoFromParent) scheduleFocus('targets', true)
    else if (viewChanged) scheduleFocus('view', true)
  },
  { deep: true },
)

onMounted(async () => {
  mounted = true
  lastPropsView = props.view
  lastPropsTargets = sanitizeTargets(props.targets)
  const root = rootRef.value
  const canvas = canvasRef.value
  if (!root || !canvas) return
  try {
    const instance = new THREE.WebGLRenderer({
      canvas,
      antialias: true,
      alpha: true,
      powerPreference: 'high-performance',
    })
    instance.setClearColor(0x000000, 0)
    instance.outputColorSpace = THREE.SRGBColorSpace
    instance.toneMapping = THREE.ACESFilmicToneMapping
    instance.toneMappingExposure = 1.06
    instance.shadowMap.enabled = true
    instance.shadowMap.type = THREE.PCFShadowMap
    renderer = instance
  } catch (error) {
    webglError.value = '当前环境无法创建三维视图，请启用 WebGL 或硬件加速后重试。'
    console.error('三维场景初始化失败：', error)
    return
  }

  controls = new OrbitControls(camera, canvas)
  controls.enableDamping = true
  controls.dampingFactor = 0.08
  controls.rotateSpeed = 0.68
  controls.zoomSpeed = 0.86
  controls.panSpeed = 0.78
  controls.minDistance = 0.9
  controls.maxDistance = 1600
  controls.minPolarAngle = 0.1
  controls.maxPolarAngle = Math.PI * 0.492
  controls.target.set(0, 0, -8)
  controls.addEventListener('start', handleControlsStart)
  controls.addEventListener('change', handleControlsChange)
  controls.update()

  canvas.addEventListener('pointerdown', onCanvasPointerDown)
  canvas.addEventListener('pointerup', onCanvasPointerUp)
  canvas.addEventListener('pointermove', onCanvasPointerMove)
  canvas.addEventListener('pointerleave', onCanvasPointerLeave)

  setupLights()
  rebuildScene()

  resizeObserver = new ResizeObserver(() => resizeRenderer())
  resizeObserver.observe(root)
  window.addEventListener('resize', resizeRenderer)

  resizeRenderer()
  await nextTick()
  if (hasValidSize) {
    focusTargetsOrView(false)
    cameraInitialized = true
  }
  rafId = requestAnimationFrame(renderFrame)
})

onBeforeUnmount(() => {
  mounted = false
  if (rafId) cancelAnimationFrame(rafId)
  rafId = 0
  if (resizeObserver) resizeObserver.disconnect()
  resizeObserver = null
  window.removeEventListener('resize', resizeRenderer)
  const canvas = canvasRef.value
  if (canvas) {
    canvas.removeEventListener('pointerdown', onCanvasPointerDown)
    canvas.removeEventListener('pointerup', onCanvasPointerUp)
    canvas.removeEventListener('pointermove', onCanvasPointerMove)
    canvas.removeEventListener('pointerleave', onCanvasPointerLeave)
  }
  if (controls) {
    controls.removeEventListener('start', handleControlsStart)
    controls.removeEventListener('change', handleControlsChange)
    controls.dispose()
    controls = null
  }
  disposeWorld()
  if (renderer) {
    renderer.dispose()
    renderer.forceContextLoss()
    renderer = null
  }
  sceneReady = false
  cameraTween = null
  pendingFocus = null
  focusQueued = false
  pointerStart = null
})

defineExpose({ resetView })
</script>

<template>
  <section
    ref="rootRef"
    class="mine-scene"
    :class="{ 'is-compact': isCompact, 'is-narrow': isNarrow }"
    aria-label="模拟矿井三维空间场景"
  >
    <canvas
      ref="canvasRef"
      class="mine-canvas"
      role="img"
      aria-label="模拟矿井三维示意模型：地面混凝土拱门、地块草木与地下拱形巷道。可拖动旋转、滚轮缩放，并点击断面、测温点、巷道或拱门选择对象。"
    ></canvas>

    <div class="atmosphere" aria-hidden="true"></div>
    <div class="frame-corners" aria-hidden="true"><i></i><i></i><i></i><i></i></div>

    <div v-if="!webglError" class="scene-meta" data-ui-block>
      <div class="scene-meta__main">
        <span class="meta-kicker">当前视图</span>
        <strong>{{ viewTitle }}</strong>
      </div>
      <div class="scene-meta__tags">
        <span class="meta-tag meta-tag--epoch"><i></i>期次 {{ epochText }}</span>
        <span v-if="xrayMode" class="meta-tag meta-tag--xray">井下聚焦</span>
        <span v-if="normalized.demo" class="meta-tag meta-tag--demo">示例数据</span>
        <span class="meta-tag meta-tag--model">示意模型</span>
        <span class="meta-tag meta-tag--coord">东北高 · 米制</span>
      </div>
    </div>

    <aside
      v-if="!webglError && normalized.hasData"
      class="legend-card"
      data-ui-block
      aria-label="场景图例"
    >
      <div class="legend-head"><span>图例</span><i></i></div>
      <ul class="legend-list">
        <li v-for="route in routeLegend" :key="route.id">
          <span class="legend-swatch legend-swatch--route" :style="{ color: route.color }"></span>
          <span>{{ route.id }} {{ route.name }}</span>
        </li>
        <li><span class="legend-swatch legend-swatch--section"></span><span>断面标记</span></li>
        <li><span class="legend-swatch legend-swatch--cool"></span><span>正常测温</span></li>
        <li><span class="legend-swatch legend-swatch--hot"></span><span>异常测温</span></li>
      </ul>
      <div class="legend-stats">
        <span><b>{{ counts.routes }}</b> 巷道</span>
        <i></i>
        <span><b>{{ counts.sections }}</b> 断面</span>
        <i></i>
        <span><b>{{ counts.temps }}</b> 测温点</span>
      </div>
    </aside>

    <Transition name="selection">
      <div
        v-if="selectionSummary && !webglError"
        class="selection-toast"
        data-ui-block
        role="status"
        aria-live="polite"
      >
        <svg class="selection-icon" viewBox="0 0 20 20" aria-hidden="true">
          <circle cx="10" cy="10" r="4" fill="none" stroke="currentColor" stroke-width="1.5" />
          <path
            d="M10 2v4M10 14v4M2 10h4M14 10h4"
            fill="none"
            stroke="currentColor"
            stroke-width="1.5"
            stroke-linecap="round"
          />
        </svg>
        <span class="selection-text">{{ selectionSummary }}</span>
      </div>
    </Transition>

    <div class="scene-tools" data-ui-block>
      <div class="compass" aria-hidden="true" title="指北针">
        <div ref="compassNeedleRef" class="compass-needle">
          <svg viewBox="0 0 56 56">
            <path class="compass-tip" d="M28 16L34 35L28 31L22 35Z" />
            <path class="compass-tail" d="M28 31L31 41L28 48L25 41Z" />
          </svg>
          <span>北</span>
        </div>
      </div>
      <button type="button" class="reset-button" :disabled="Boolean(webglError)" @click="resetView">
        <svg viewBox="0 0 20 20" aria-hidden="true">
          <path
            d="M4.4 7.7A6.3 6.3 0 1 1 4.2 12"
            fill="none"
            stroke="currentColor"
            stroke-width="1.5"
            stroke-linecap="round"
          />
          <path
            d="M4.1 4v4h4"
            fill="none"
            stroke="currentColor"
            stroke-width="1.5"
            stroke-linecap="round"
            stroke-linejoin="round"
          />
        </svg>
        <span>复位视角</span>
      </button>
    </div>

    <button
      v-for="label in labelDefs"
      :key="label.id"
      type="button"
      class="mine-label"
      :class="{ 'is-active': isTarget(label.id) }"
      :style="{ '--tone': label.color }"
      :data-mine-label="label.id"
      :aria-label="`定位到${displayLabelText(label)}`"
      @click="chooseTarget(label.id)"
    >
      <span class="label-text">{{ displayLabelText(label) }}</span>
    </button>

    <div v-if="webglError" class="webgl-error" role="alert" data-ui-block>
      <div class="state-icon state-icon--warn" aria-hidden="true">
        <svg viewBox="0 0 24 24">
          <path d="M12 4l8.5 15h-17L12 4z" fill="none" stroke="currentColor" stroke-width="1.7" />
          <path d="M12 9v4.8M12 16.7v.2" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" />
        </svg>
      </div>
      <strong>三维视图未能启动</strong>
      <span>{{ webglError }}</span>
    </div>

    <div v-else-if="!normalized.hasData" class="empty-state" data-ui-block>
      <div class="state-icon" aria-hidden="true">
        <svg viewBox="0 0 24 24">
          <path d="M12 3.5L21 8l-9 4.5L3 8l9-4.5z" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round" />
          <path d="M3 12.2l9 4.5 9-4.5M3 16.4l9 4.5 9-4.5" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round" />
        </svg>
      </div>
      <strong>暂无三维场景数据</strong>
      <span>等待巷道中线、断面与测温点数据接入</span>
    </div>
  </section>
</template>

<style scoped>
.mine-scene {
  position: relative;
  width: 100%;
  height: 100%;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
  isolation: isolate;
  color: #e7f3f7;
  font-family:
    "Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", "Noto Sans SC",
    sans-serif;
  line-height: 1.5;
  text-align: left;
  user-select: none;
  -webkit-font-smoothing: antialiased;
  background:
    radial-gradient(ellipse 64% 60% at 61% 36%, rgba(39, 104, 132, 0.42) 0%, transparent 68%),
    radial-gradient(ellipse 46% 62% at 17% 78%, rgba(22, 65, 94, 0.28) 0%, transparent 72%),
    linear-gradient(166deg, #0a1e2f 0%, #071625 44%, #050f1a 100%);
}

.mine-scene *,
.mine-scene *::before,
.mine-scene *::after {
  box-sizing: border-box;
}

.mine-canvas {
  position: absolute;
  inset: 0;
  z-index: 1;
  display: block;
  width: 100%;
  height: 100%;
  outline: none;
  cursor: grab;
  touch-action: none;
}

.mine-canvas:active {
  cursor: grabbing !important;
}

.atmosphere {
  position: absolute;
  inset: 0;
  z-index: 2;
  overflow: hidden;
  pointer-events: none;
  background:
    radial-gradient(ellipse at 52% 46%, transparent 44%, rgba(2, 8, 15, 0.46) 100%),
    linear-gradient(180deg, rgba(4, 14, 24, 0.34) 0%, transparent 17%, transparent 81%, rgba(3, 10, 17, 0.48) 100%);
}

.atmosphere::before {
  position: absolute;
  inset: 0;
  content: "";
  opacity: 0.62;
  background-image:
    linear-gradient(rgba(129, 191, 215, 0.055) 1px, transparent 1px),
    linear-gradient(90deg, rgba(129, 191, 215, 0.055) 1px, transparent 1px);
  background-size: 58px 58px;
  -webkit-mask-image: radial-gradient(ellipse 68% 72% at 54% 46%, rgba(0, 0, 0, 0.84) 0%, transparent 73%);
  mask-image: radial-gradient(ellipse 68% 72% at 54% 46%, rgba(0, 0, 0, 0.84) 0%, transparent 73%);
}

.frame-corners {
  position: absolute;
  inset: 11px;
  z-index: 3;
  pointer-events: none;
}

.frame-corners i {
  position: absolute;
  width: 17px;
  height: 17px;
  opacity: 0.7;
  border-color: rgba(164, 216, 231, 0.27);
  border-style: solid;
  border-width: 0;
}

.frame-corners i:nth-child(1) {
  top: 0;
  left: 0;
  border-top-width: 1px;
  border-left-width: 1px;
  border-top-left-radius: 4px;
}

.frame-corners i:nth-child(2) {
  top: 0;
  right: 0;
  border-top-width: 1px;
  border-right-width: 1px;
  border-top-right-radius: 4px;
}

.frame-corners i:nth-child(3) {
  right: 0;
  bottom: 0;
  border-right-width: 1px;
  border-bottom-width: 1px;
  border-bottom-right-radius: 4px;
}

.frame-corners i:nth-child(4) {
  bottom: 0;
  left: 0;
  border-bottom-width: 1px;
  border-left-width: 1px;
  border-bottom-left-radius: 4px;
}

.scene-meta {
  position: absolute;
  top: 14px;
  right: 16px;
  z-index: 4;
  display: flex;
  max-width: min(360px, calc(100% - 26px));
  flex-direction: column;
  align-items: flex-end;
  gap: 7px;
  pointer-events: none;
}

.scene-meta__main {
  display: flex;
  align-items: baseline;
  gap: 8px;
  padding: 7px 12px;
  border: 1px solid rgba(137, 200, 219, 0.2);
  border-radius: 10px;
  background: linear-gradient(135deg, rgba(7, 24, 38, 0.88), rgba(7, 18, 30, 0.7));
  box-shadow: 0 8px 25px rgba(0, 0, 0, 0.17);
  backdrop-filter: blur(12px);
}

.meta-kicker {
  color: #84a7b6;
  font-size: 10px;
  font-weight: 500;
  letter-spacing: 0.13em;
  white-space: nowrap;
}

.scene-meta__main strong {
  color: #edf9fb;
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 0.045em;
  white-space: nowrap;
}

.scene-meta__tags {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 5px;
}

.meta-tag {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 8px;
  border: 1px solid rgba(127, 182, 199, 0.15);
  border-radius: 999px;
  background: rgba(6, 19, 31, 0.66);
  color: #9cbac7;
  font-size: 10px;
  font-weight: 500;
  line-height: 1.45;
  letter-spacing: 0.025em;
  white-space: nowrap;
  backdrop-filter: blur(9px);
}

.meta-tag--epoch {
  color: #bedfe7;
}

.meta-tag--epoch i {
  display: block;
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: #69e2dc;
  box-shadow: 0 0 7px rgba(104, 225, 218, 0.72);
}

.meta-tag--demo {
  border-color: rgba(255, 195, 108, 0.28);
  background: rgba(56, 38, 18, 0.48);
  color: #ffd08c;
}

.meta-tag--model {
  color: #a4c8d4;
}

.meta-tag--xray {
  border-color: rgba(112, 229, 221, 0.3);
  background: rgba(11, 54, 59, 0.48);
  color: #a5f1e9;
}

.legend-card {
  position: absolute;
  top: 63px;
  left: 16px;
  z-index: 4;
  width: 158px;
  padding: 12px 12px 10px;
  border: 1px solid rgba(130, 189, 210, 0.17);
  border-radius: 13px;
  background: linear-gradient(158deg, rgba(8, 26, 42, 0.84), rgba(5, 16, 27, 0.72));
  box-shadow: 0 15px 38px rgba(0, 0, 0, 0.2);
  color: #bdd7e1;
  font-size: 11px;
  pointer-events: none;
  backdrop-filter: blur(14px);
}

.legend-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 9px;
  color: #e1f2f6;
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.19em;
}

.legend-head i {
  width: 35px;
  height: 1px;
  background: linear-gradient(90deg, rgba(108, 218, 221, 0.5), transparent);
}

.legend-list {
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.legend-list li {
  display: flex;
  align-items: center;
  gap: 8px;
  line-height: 1.32;
  white-space: nowrap;
}

.legend-swatch {
  display: inline-block;
  flex: none;
  width: 17px;
  height: 8px;
  border-radius: 3px;
}

.legend-swatch--route {
  height: 4px;
  border-radius: 3px;
  background: currentColor;
  box-shadow: 0 0 8px currentColor;
}

.legend-swatch--section {
  width: 15px;
  height: 10px;
  border: 1.5px solid #b7edf2;
  border-radius: 6px 6px 2px 2px;
  background: rgba(127, 223, 235, 0.08);
}

.legend-swatch--cool,
.legend-swatch--hot {
  width: 9px;
  height: 9px;
  margin-right: 4px;
  margin-left: 4px;
  border-radius: 50%;
}

.legend-swatch--cool {
  background: #8ae9d6;
  box-shadow: 0 0 7px rgba(138, 233, 214, 0.55);
}

.legend-swatch--hot {
  background: #ffb06b;
  box-shadow: 0 0 8px rgba(255, 150, 86, 0.78);
}

.legend-stats {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 4px;
  margin-top: 10px;
  padding-top: 9px;
  border-top: 1px solid rgba(128, 182, 200, 0.13);
  color: #819eac;
  font-size: 9.5px;
  line-height: 1.4;
  white-space: nowrap;
}

.legend-stats b {
  margin-right: 1px;
  color: #d9eef3;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.legend-stats i {
  width: 1px;
  height: 9px;
  background: rgba(130, 183, 202, 0.18);
}

.selection-toast {
  position: absolute;
  bottom: 18px;
  left: 50%;
  z-index: 8;
  display: flex;
  align-items: center;
  gap: 8px;
  max-width: min(540px, calc(100% - 370px));
  padding: 8px 14px 8px 10px;
  border: 1px solid rgba(255, 199, 112, 0.45);
  border-radius: 999px;
  background: linear-gradient(90deg, rgba(39, 30, 17, 0.93), rgba(10, 23, 31, 0.91));
  box-shadow:
    0 10px 32px rgba(0, 0, 0, 0.36),
    0 0 24px rgba(255, 177, 88, 0.1);
  color: #fff2da;
  font-size: 11.5px;
  line-height: 1.45;
  letter-spacing: 0.015em;
  pointer-events: none;
  transform: translateX(-50%);
  backdrop-filter: blur(12px);
}

.selection-icon {
  flex: none;
  width: 17px;
  height: 17px;
  color: #ffca7a;
}

.selection-text {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.selection-enter-active,
.selection-leave-active {
  transition:
    opacity 0.2s ease,
    transform 0.2s ease;
}

.selection-enter-from,
.selection-leave-to {
  opacity: 0;
  transform: translateX(-50%) translateY(8px);
}

.scene-tools {
  position: absolute;
  right: 16px;
  bottom: 15px;
  z-index: 5;
  display: flex;
  align-items: center;
  gap: 8px;
  pointer-events: auto;
}

.compass {
  position: relative;
  width: 46px;
  height: 46px;
  flex: none;
  border: 1px solid rgba(142, 202, 220, 0.24);
  border-radius: 50%;
  background: radial-gradient(circle at center, rgba(18, 44, 62, 0.93), rgba(5, 16, 27, 0.89));
  box-shadow:
    inset 0 0 0 4px rgba(12, 33, 49, 0.62),
    0 8px 22px rgba(0, 0, 0, 0.26);
  backdrop-filter: blur(12px);
}

.compass::before {
  position: absolute;
  inset: 7px;
  border: 1px dashed rgba(133, 196, 214, 0.17);
  border-radius: 50%;
  content: "";
}

.compass::after {
  position: absolute;
  top: 50%;
  left: 50%;
  z-index: 2;
  width: 3px;
  height: 3px;
  border-radius: 50%;
  background: #e4f7fb;
  box-shadow: 0 0 5px rgba(159, 230, 243, 0.7);
  content: "";
  transform: translate(-50%, -50%);
}

.compass-needle {
  position: absolute;
  inset: 3px;
  transform-origin: 50% 50%;
  will-change: transform;
}

.compass-needle svg {
  display: block;
  width: 100%;
  height: 100%;
  overflow: visible;
}

.compass-tip {
  fill: #ffca7a;
}

.compass-tail {
  fill: #65d8d9;
  opacity: 0.6;
}

.compass-needle span {
  position: absolute;
  top: 1px;
  left: 50%;
  color: #ffd494;
  font-size: 8px;
  font-weight: 600;
  line-height: 1;
  letter-spacing: 0;
  pointer-events: none;
  transform: translateX(-50%);
}

.reset-button {
  display: inline-flex;
  height: 34px;
  align-items: center;
  justify-content: center;
  gap: 6px;
  padding: 0 11px;
  border: 1px solid rgba(129, 188, 207, 0.2);
  border-radius: 10px;
  background: rgba(7, 22, 36, 0.8);
  color: #bcd8e2;
  font-size: 11px;
  font-weight: 500;
  letter-spacing: 0.035em;
  white-space: nowrap;
  cursor: pointer;
  backdrop-filter: blur(12px);
  transition:
    border-color 0.18s ease,
    background 0.18s ease,
    color 0.18s ease;
}

.reset-button svg {
  width: 14px;
  height: 14px;
  flex: none;
}

.reset-button:hover {
  border-color: rgba(125, 229, 224, 0.46);
  background: rgba(12, 38, 52, 0.92);
  color: #ebfcfe;
}

.reset-button:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.mine-label {
  position: absolute;
  top: 0;
  left: 0;
  z-index: 6;
  display: none;
  max-width: 240px;
  align-items: center;
  padding: 5px 9px 5px 10px;
  border: 1px solid rgba(133, 202, 220, 0.28);
  border-radius: 8px;
  background: linear-gradient(180deg, rgba(8, 25, 40, 0.93), rgba(5, 17, 29, 0.89));
  box-shadow: 0 5px 16px rgba(0, 0, 0, 0.3);
  color: #dceff5;
  font-family: inherit;
  font-size: 10.5px;
  font-weight: 500;
  line-height: 1.35;
  letter-spacing: 0.02em;
  text-align: left;
  white-space: nowrap;
  cursor: pointer;
  pointer-events: auto;
  backdrop-filter: blur(9px);
  transition:
    border-color 0.16s ease,
    background 0.16s ease,
    color 0.16s ease,
    box-shadow 0.16s ease;
}

.mine-label::before {
  display: block;
  width: 6px;
  height: 6px;
  flex: none;
  margin-right: 7px;
  border-radius: 50%;
  background: var(--tone, #87e9ee);
  box-shadow: 0 0 8px var(--tone, #87e9ee);
  content: "";
}

.mine-label::after {
  position: absolute;
  bottom: -9px;
  left: var(--stem-x, 50%);
  width: 1px;
  height: 9px;
  background: linear-gradient(to bottom, var(--tone, #87e9ee), transparent);
  opacity: 0.72;
  content: "";
  pointer-events: none;
}

.mine-label[data-placement="below"]::after {
  top: -9px;
  bottom: auto;
  background: linear-gradient(to top, var(--tone, #87e9ee), transparent);
}

.mine-label:hover {
  z-index: 8;
  border-color: rgba(173, 229, 238, 0.62);
  background: rgba(14, 37, 52, 0.96);
  color: #ffffff;
}

.mine-label.is-active {
  z-index: 7;
  border-color: rgba(255, 201, 119, 0.8);
  background: linear-gradient(180deg, rgba(48, 36, 18, 0.96), rgba(18, 22, 26, 0.93));
  box-shadow:
    0 0 0 1px rgba(255, 201, 119, 0.12),
    0 6px 20px rgba(0, 0, 0, 0.42),
    0 0 22px rgba(255, 183, 92, 0.16);
  color: #fff8ea;
  font-weight: 600;
}

.mine-label.is-active::before {
  background: #ffca78;
  box-shadow: 0 0 10px #ffc46c;
}

.mine-label:focus-visible {
  z-index: 9;
  outline: 2px solid #ffe0a8;
  outline-offset: 2px;
}

.label-text {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
}

.webgl-error,
.empty-state {
  position: absolute;
  top: 50%;
  left: 50%;
  z-index: 9;
  display: flex;
  width: min(360px, calc(100% - 32px));
  flex-direction: column;
  align-items: center;
  gap: 8px;
  padding: 22px 24px;
  border: 1px solid rgba(131, 188, 206, 0.18);
  border-radius: 16px;
  background: rgba(7, 22, 35, 0.84);
  box-shadow: 0 18px 50px rgba(0, 0, 0, 0.32);
  color: #b8d3de;
  text-align: center;
  pointer-events: none;
  transform: translate(-50%, -50%);
  backdrop-filter: blur(14px);
}

.webgl-error strong,
.empty-state strong {
  color: #ecf7fa;
  font-size: 14px;
  font-weight: 600;
  letter-spacing: 0.035em;
}

.webgl-error > span:last-child,
.empty-state > span:last-child {
  color: #8eabb9;
  font-size: 11.5px;
  line-height: 1.65;
}

.state-icon {
  display: grid;
  width: 44px;
  height: 44px;
  margin-bottom: 2px;
  border: 1px solid rgba(101, 224, 221, 0.2);
  border-radius: 13px;
  background: rgba(91, 216, 215, 0.08);
  color: #7be3df;
  place-items: center;
}

.state-icon svg {
  width: 22px;
  height: 22px;
}

.state-icon--warn {
  border-color: rgba(255, 187, 107, 0.23);
  background: rgba(255, 187, 107, 0.09);
  color: #ffc47c;
}

.is-compact .legend-card {
  display: none;
}

.is-compact .scene-meta {
  top: 10px;
  right: 10px;
  max-width: calc(100% - 20px);
}

.is-compact .meta-tag--coord,
.is-compact .meta-tag--model {
  display: none;
}

.is-compact .selection-toast {
  bottom: 62px;
  max-width: calc(100% - 24px);
  padding: 7px 12px 7px 9px;
  font-size: 11px;
}

.is-compact .scene-tools {
  right: 10px;
  bottom: 10px;
}

.is-compact .reset-button {
  width: 34px;
  padding: 0;
}

.is-compact .reset-button span {
  display: none;
}

.is-narrow .scene-meta__main {
  gap: 6px;
  padding: 6px 10px;
}

.is-narrow .meta-kicker {
  display: none;
}

.is-narrow .selection-toast {
  bottom: 58px;
}

@media (prefers-reduced-motion: reduce) {
  .selection-enter-active,
  .selection-leave-active,
  .mine-label,
  .reset-button {
    transition: none;
  }
}

</style>
