<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import MineScene from './MineScene.vue'
import AnalysisPanel from './components/AnalysisPanel.vue'
import PlanMap from './components/PlanMap.vue'
import SceneBoundary from './components/SceneBoundary.vue'
import UiIcon from './components/UiIcon.vue'
import type { IconName } from './utils/icons'
import {
  canonicalTargets,
  fileExtension,
  formatNumber,
  formatSigned,
  horizontalLength,
  isFiniteNumber,
  isPoint3,
  resolveSceneId,
  safeFileUrl,
  verticalDelta,
  type ActionKind,
  type MineRoute,
  type MineSection,
  type MineTemp,
  type Point3,
  type QueryFile,
  type QueryResponse,
  type SceneData,
  type ViewMode,
  type WorkMode,
} from './utils/scene'

type SelectionKind = 'section' | 'temp' | 'route' | 'portal' | 'unknown'
type MetricTone = 'default' | 'accent' | 'warn'
type TemplateId = 'M01' | 'M02' | 'M03'

interface SelectionMetric {
  label: string
  value: string
  unit?: string
  tone?: MetricTone
  text?: boolean
}

interface SelectionInfo {
  eyebrow: string
  title: string
  subtitle: string
  icon: IconName
  metrics: SelectionMetric[]
  columns: 2 | 3
  coordinates: Point3 | null
}

interface QuickQuestion {
  code: string
  label: string
  full: string
  hint: string
}

interface TemplateAction {
  id: TemplateId
  name: string
  summary: string
}

interface QueryPayload {
  text: string
  route: string
  target?: string
  question?: string
}

interface RequestDescriptor {
  payload: QueryPayload
  kind: ActionKind
  pendingText: string
  quickCode: string
}

const VIEW_OPTIONS: Array<{ value: ViewMode; label: string }> = [
  { value: '全景', label: '全景' },
  { value: '地面', label: '地面' },
  { value: '地下', label: '地下' },
]

const WORK_OPTIONS: Array<{ value: WorkMode; label: string; icon: IconName }> = [
  { value: '三维', label: '三维场景', icon: 'cube' },
  { value: '二维', label: '二维平面', icon: 'map' },
]

const QUICK_QUESTIONS: QuickQuestion[] = [
  { code: 'Q01', label: '井口位置', full: '井口在哪里？', hint: '定位实测井口并显示点号' },
  { code: 'Q02', label: '巷道长度', full: '这条巷道有多长？', hint: '返回当前巷道已测水平长度' },
  { code: 'Q03', label: '起终点高差', full: '巷道起终点高差多少？', hint: '终点高程减起点高程，说明升降方向' },
  { code: 'Q04', label: '最窄断面', full: '哪个已测断面最窄？', hint: '返回最小净宽、断面编号和里程' },
  { code: 'Q05', label: '净高最小', full: '哪个已测断面净高最小？', hint: '返回最小净高、断面编号和里程' },
  { code: 'Q06', label: '断面尺寸', full: '这个断面有多宽、多高？', hint: '需先选中当前路线内的一个已测断面' },
  { code: 'Q07', label: '最高温度', full: '拱门周边哪个测温点温度最高？', hint: '返回最高温点号、温度与部位' },
  { code: 'Q08', label: '异常点数', full: '有几个热异常点？', hint: '按点号去重统计全部热异常点' },
]

const TEMPLATE_ACTIONS: TemplateAction[] = [
  { id: 'M01', name: '井上下综合平面图', summary: '拱门 · 井口 · 巷道中线' },
  { id: 'M02', name: '巷道断面位置图', summary: '中线 · 里程 · 重点断面' },
  { id: 'M03', name: '地表热异常分布图', summary: '测点 · 异常状态 · 最高温' },
]

const MODE_LABELS: Record<string, string> = {
  fixed: '固定规则',
  rule: '固定规则',
  rule_based: '固定规则',
  rules: '固定规则',
  query: '规则问答',
  qa: '规则问答',
  locate: '场景定位',
  location: '场景定位',
  scene: '场景定位',
  llm: '智能问答',
  qwen: '智能问答',
  model: '智能问答',
  map: '专业制图',
  qgis: '专业制图',
  layout: '专业制图',
  report: '报告生成',
  briefing: '文字简报',
  brief: '文字简报',
  mock: '模拟服务',
  demo: '模拟服务',
}

const scene = ref<SceneData | null>(null)
const sceneLoading = ref(true)
const sceneError = ref('')
const sceneRenderKey = ref(0)

const view = ref<ViewMode>('全景')
const workMode = ref<WorkMode>('三维')
const hasOpened2D = ref(false)
const isFullscreen = ref(false)
const canFullscreen = typeof document !== 'undefined' && typeof document.documentElement.requestFullscreen === 'function'

const selectedId = ref('')
const targets = ref<string[]>([])
const activeRoute = ref('')

const queryText = ref('')
const queryInputError = ref('')
const queryError = ref('')
const pendingKind = ref<ActionKind | null>(null)
const pendingText = ref('')
const lastResult = ref<QueryResponse | null>(null)
const lastActionKind = ref<ActionKind>('query')
const lastQuickCode = ref('')
const lastRequest = ref<RequestDescriptor | null>(null)

const responseDock = ref<HTMLElement | null>(null)

let sceneAbort: AbortController | null = null
let queryAbort: AbortController | null = null
let querySequence = 0
let unmounted = false

const isBusy = computed(() => pendingKind.value !== null)

const activeRouteData = computed<MineRoute | null>(() => {
  return scene.value?.routes.find((route) => route.id === activeRoute.value) ?? null
})

const selectedSection = computed<MineSection | null>(() => {
  return scene.value?.sections.find((section) => section.id === selectedId.value) ?? null
})

const selectedTemp = computed<MineTemp | null>(() => {
  return scene.value?.temps.find((item) => item.id === selectedId.value) ?? null
})

const selectedRoute = computed<MineRoute | null>(() => {
  return scene.value?.routes.find((route) => route.id === selectedId.value) ?? null
})

const selectionKind = computed<SelectionKind | null>(() => {
  if (!scene.value || !selectedId.value) return null
  if (selectedId.value === 'portal') return 'portal'
  if (selectedSection.value) return 'section'
  if (selectedTemp.value) return 'temp'
  if (selectedRoute.value) return 'route'
  return 'unknown'
})

const selectionInfo = computed<SelectionInfo | null>(() => {
  const data = scene.value
  const kind = selectionKind.value
  if (!data || !kind) return null

  if (kind === 'section' && selectedSection.value) {
    const section = selectedSection.value
    const routeName = data.routes.find((route) => route.id === section.route)?.name ?? section.route
    return {
      eyebrow: '已测断面',
      title: section.id,
      subtitle: `${routeName} · 里程 ${formatNumber(section.s, 1)} 米`,
      icon: 'arch',
      columns: 3,
      metrics: [
        { label: '净宽', value: formatNumber(section.width, 2), unit: '米', tone: 'accent' },
        { label: '净高', value: formatNumber(section.height, 2), unit: '米', tone: 'accent' },
        { label: '断面里程', value: formatNumber(section.s, 1), unit: '米' },
      ],
      coordinates: isPoint3(section.pos) ? section.pos : null,
    }
  }

  if (kind === 'temp' && selectedTemp.value) {
    const temp = selectedTemp.value
    return {
      eyebrow: '地表测温点',
      title: temp.id,
      subtitle: temp.abnormal ? '温度超过异常判定阈值' : '当前处于正常温度范围',
      icon: 'spark',
      columns: 3,
      metrics: [
        {
          label: '实测温度',
          value: formatNumber(temp.temp, 1),
          unit: '°C',
          tone: temp.abnormal ? 'warn' : 'accent',
        },
        { label: '测温部位', value: temp.name || '未注明', text: true },
        {
          label: '热状态',
          value: temp.abnormal ? '异常' : '正常',
          tone: temp.abnormal ? 'warn' : 'accent',
          text: true,
        },
      ],
      coordinates: isPoint3(temp.pos) ? temp.pos : null,
    }
  }

  if (kind === 'route' && selectedRoute.value) {
    const route = selectedRoute.value
    const points = route.points.filter(isPoint3)
    const sectionCount = data.sections.filter((section) => section.route === route.id).length
    return {
      eyebrow: '巷道中线',
      title: route.id,
      subtitle: `${route.name} · 巷道中线`,
      icon: 'map',
      columns: 2,
      metrics: [
        { label: '水平长度', value: formatNumber(horizontalLength(route), 1), unit: '米', tone: 'accent' },
        { label: '起终点高差', value: formatSigned(verticalDelta(route), 1), unit: '米' },
        { label: '已测断面', value: `${sectionCount}`, unit: '处' },
        { label: '起点高程', value: formatNumber(points[0]?.[2], 1), unit: '米' },
      ],
      coordinates: points[0] ?? null,
    }
  }

  if (kind === 'portal') {
    const routeLabel = activeRouteData.value ? `${activeRouteData.value.name} ${activeRouteData.value.id}` : '主巷 R1'
    return {
      eyebrow: '地面入口',
      title: '地面拱门',
      subtitle: '井上下共用入口 · 朝北（+Y）进入',
      icon: 'arch',
      columns: 2,
      metrics: [
        { label: '入口高程', value: formatNumber(data.portal[2], 2), unit: '米', tone: 'accent' },
        { label: '进入方向', value: '+Y（朝北）', text: true },
        { label: '关联路线', value: routeLabel, text: true },
        { label: '坐标基准', value: '局部米制', text: true },
      ],
      coordinates: data.portal,
    }
  }

  return {
    eyebrow: '定位目标',
    title: selectedId.value,
    subtitle: '查询返回的目标编号',
    icon: 'pin',
    columns: 2,
    metrics: [],
    coordinates: null,
  }
})

const scopeTargetId = computed<string | null>(() => {
  if (!scene.value || !selectedId.value) return null
  const section = selectedSection.value
  if (section) return section.route === activeRoute.value ? section.id : null
  if (selectedTemp.value) return selectedTemp.value.id
  const route = selectedRoute.value
  if (route) return route.id === activeRoute.value ? route.id : null
  if (selectedId.value === 'portal') return 'portal'
  return null
})

const scopeTargetLabel = computed(() => {
  if (scopeTargetId.value) return targetChipLabel(scopeTargetId.value)
  if (selectedId.value) return '所选对象不在当前范围'
  return '未选对象'
})

const scopeHasWarning = computed(() => Boolean(selectedId.value) && !scopeTargetId.value)

const qaStateText = computed(() => {
  if (pendingText.value) return pendingText.value
  if (lastResult.value) return modeLabel(lastResult.value.mode, lastActionKind.value)
  return '等待提问'
})

const datasetBadgeLabel = computed(() => {
  if (!scene.value) return '数据加载中'
  return scene.value.demo ? '模拟数据' : '实测数据'
})

const currentViewHint = computed(() => {
  if (workMode.value === '二维') return '局部坐标 · 东为 X · 北为 Y · 米'
  if (view.value === '全景') return '地面与地下总览 · 点击对象可联动'
  if (view.value === '地面') return '地面拱门视角'
  return '地下巷道视角'
})

function asRecord(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null
}

function normalizeSceneData(raw: unknown): SceneData {
  const root = asRecord(raw)
  const portal = root?.portal
  if (
    !root ||
    !isPoint3(portal) ||
    !Array.isArray(root.routes) ||
    !Array.isArray(root.sections) ||
    !Array.isArray(root.temps)
  ) {
    throw new Error('场景数据格式不完整，请检查数据服务。')
  }

  const routes: MineRoute[] = []
  for (const item of root.routes) {
    const record = asRecord(item)
    if (!record || typeof record.id !== 'string' || !record.id.trim() || !Array.isArray(record.points)) continue
    const points = record.points.filter(isPoint3)
    if (points.length === 0) continue
    routes.push({
      id: record.id,
      name: typeof record.name === 'string' && record.name.trim() ? record.name : record.id,
      points,
    })
  }

  const sections: MineSection[] = []
  for (const item of root.sections) {
    const record = asRecord(item)
    if (
      !record ||
      typeof record.id !== 'string' ||
      !record.id.trim() ||
      typeof record.route !== 'string' ||
      !isFiniteNumber(record.s) ||
      !isFiniteNumber(record.width) ||
      !isFiniteNumber(record.height) ||
      !isPoint3(record.pos)
    ) {
      continue
    }
    sections.push({
      id: record.id,
      route: record.route,
      s: record.s,
      width: record.width,
      height: record.height,
      pos: record.pos,
    })
  }

  const temps: MineTemp[] = []
  for (const item of root.temps) {
    const record = asRecord(item)
    if (
      !record ||
      typeof record.id !== 'string' ||
      !record.id.trim() ||
      typeof record.name !== 'string' ||
      !isFiniteNumber(record.temp) ||
      !isPoint3(record.pos)
    ) {
      continue
    }
    temps.push({
      id: record.id,
      name: record.name,
      temp: record.temp,
      abnormal: Boolean(record.abnormal),
      pos: record.pos,
    })
  }

  return {
    demo: Boolean(root.demo),
    epoch: typeof root.epoch === 'string' ? root.epoch : '',
    portal,
    routes,
    sections,
    temps,
  }
}

function normalizeQueryResponse(raw: unknown): QueryResponse {
  const root = asRecord(raw)
  if (!root || typeof root.answer !== 'string') {
    throw new Error('问答服务返回的数据格式不正确，请稍后重试。')
  }

  const resultTargets: string[] = []
  if (Array.isArray(root.targets)) {
    for (const item of root.targets) {
      if (typeof item === 'string' || typeof item === 'number') {
        const value = String(item).trim()
        if (value) resultTargets.push(value)
      }
    }
  }

  const resultFiles: QueryFile[] = []
  if (Array.isArray(root.files)) {
    for (const item of root.files) {
      const record = asRecord(item)
      if (record && typeof record.name === 'string' && typeof record.url === 'string') {
        const name = record.name.trim()
        const url = record.url.trim()
        if (name && url) resultFiles.push({ name, url })
      }
    }
  }

  return {
    answer: root.answer,
    targets: resultTargets,
    files: resultFiles,
    mode: typeof root.mode === 'string' ? root.mode : '',
  }
}

function extractErrorMessage(payload: unknown): string | null {
  const root = asRecord(payload)
  if (!root) return null
  const error = asRecord(root.error)
  if (error && typeof error.message === 'string' && error.message.trim()) return error.message.trim()
  if (typeof root.message === 'string' && root.message.trim()) return root.message.trim()
  if (typeof root.detail === 'string' && root.detail.trim()) return root.detail.trim()
  if (Array.isArray(root.detail)) {
    const first = asRecord(root.detail[0])
    if (first && typeof first.msg === 'string' && first.msg.trim()) return first.msg.trim()
  }
  return null
}

async function readFailureMessage(response: Response, fallback: string): Promise<string> {
  let text = ''
  try {
    text = await response.text()
  } catch {
    return `${fallback}（状态码 ${response.status}）`
  }
  if (text.trim()) {
    try {
      const parsed: unknown = JSON.parse(text)
      const message = extractErrorMessage(parsed)
      if (message) return message
    } catch {
      if (!text.trim().startsWith('<') && text.trim().length <= 160) return text.trim()
    }
  }
  return `${fallback}（状态码 ${response.status}）`
}

function isAbortError(error: unknown): boolean {
  return error instanceof DOMException && error.name === 'AbortError'
}

async function fetchWithTimeout(
  url: string,
  init: RequestInit,
  controller: AbortController,
  timeoutMs: number,
  timeoutMessage: string,
): Promise<Response> {
  let timedOut = false
  const timer = window.setTimeout(() => {
    timedOut = true
    controller.abort()
  }, timeoutMs)
  try {
    try {
      return await fetch(url, { ...init, signal: controller.signal })
    } catch (error) {
      if (timedOut) throw new Error(timeoutMessage)
      if (controller.signal.aborted) throw error
      throw new Error('无法连接本地数据服务，请确认服务已启动后重试。')
    }
  } finally {
    window.clearTimeout(timer)
  }
}

function resetSelectionFor(data: SceneData) {
  const firstSection = data.sections[0]
  const firstTemp = data.temps[0]
  const firstRoute = data.routes.find((route) => route.id === 'R1') ?? data.routes[0]

  if (firstSection) {
    selectedId.value = firstSection.id
    activeRoute.value = firstSection.route || firstRoute?.id || 'R1'
  } else if (firstTemp) {
    selectedId.value = firstTemp.id
    activeRoute.value = firstRoute?.id ?? 'R1'
  } else if (firstRoute) {
    selectedId.value = firstRoute.id
    activeRoute.value = firstRoute.id
  } else {
    selectedId.value = 'portal'
    activeRoute.value = 'R1'
  }
  targets.value = selectedId.value ? [selectedId.value] : []
}

function resetQueryState() {
  if (queryAbort) {
    queryAbort.abort()
    queryAbort = null
  }
  querySequence += 1
  pendingKind.value = null
  pendingText.value = ''
  lastResult.value = null
  lastActionKind.value = 'query'
  lastQuickCode.value = ''
  lastRequest.value = null
  queryError.value = ''
  queryInputError.value = ''
}

function initializeScene(data: SceneData) {
  resetQueryState()
  queryText.value = ''
  resetSelectionFor(data)
}

async function loadScene() {
  if (sceneAbort) sceneAbort.abort()
  const controller = new AbortController()
  sceneAbort = controller
  sceneLoading.value = true
  sceneError.value = ''

  try {
    const response = await fetchWithTimeout(
      '/api/scene',
      { method: 'GET', headers: { Accept: 'application/json' } },
      controller,
      15000,
      '场景数据请求超时，请稍后重试。',
    )
    if (!response.ok) {
      throw new Error(await readFailureMessage(response, '场景数据加载失败'))
    }
    let raw: unknown
    try {
      raw = await response.json()
    } catch {
      throw new Error('场景数据无法解析，请检查数据服务。')
    }
    const data = normalizeSceneData(raw)
    if (sceneAbort !== controller || unmounted) return
    scene.value = data
    sceneRenderKey.value += 1
    initializeScene(data)
  } catch (error) {
    if (controller.signal.aborted && sceneAbort !== controller) return
    if (isAbortError(error)) {
      if (sceneAbort === controller && !unmounted) sceneError.value = '场景加载已取消，请重试。'
      return
    }
    if (unmounted) return
    scene.value = null
    selectedId.value = ''
    targets.value = []
    activeRoute.value = ''
    lastResult.value = null
    sceneError.value = error instanceof Error ? error.message : '场景数据加载失败，请稍后重试。'
  } finally {
    if (sceneAbort === controller) {
      sceneAbort = null
      if (!unmounted) sceneLoading.value = false
    }
  }
}

function targetChipLabel(id: string): string {
  const data = scene.value
  const canonical = resolveSceneId(data, id)
  if (!data) return id
  if (canonical === 'portal') return '地面入口'
  if (data.sections.some((section) => section.id === canonical)) return `断面 ${canonical}`
  if (data.temps.some((item) => item.id === canonical)) return `测温点 ${canonical}`
  if (data.routes.some((route) => route.id === canonical)) return `巷道 ${canonical}`
  return canonical
}

function objectExists(id: string): boolean {
  const data = scene.value
  if (!data || !id) return false
  return (
    id === 'portal' ||
    data.sections.some((section) => section.id === id) ||
    data.temps.some((item) => item.id === id) ||
    data.routes.some((route) => route.id === id)
  )
}

function selectTarget(raw: string) {
  const canonical = resolveSceneId(scene.value, raw)
  if (!canonical) return
  selectedId.value = canonical
  const section = scene.value?.sections.find((item) => item.id === canonical)
  if (section) {
    if (section.route) activeRoute.value = section.route
    return
  }
  const route = scene.value?.routes.find((item) => item.id === canonical)
  if (route) activeRoute.value = route.id
}

function handleSceneSelect(id: string) {
  if (!id) return
  selectTarget(id)
  targets.value = selectedId.value ? [selectedId.value] : []
}

function selectResultTarget(id: string) {
  selectTarget(id)
}

function modeLabel(mode: string, kind: ActionKind): string {
  const value = (mode ?? '').trim()
  const fallback = kind === 'map' ? '专业制图' : kind === 'report' ? '报告生成' : '固定规则'
  if (!value) return fallback
  if (/[\u3400-\u9fff]/.test(value)) return value
  const key = value.toLowerCase()
  const exact = MODE_LABELS[key]
  if (exact) return exact
  if (key.includes('qgis') || key.includes('map') || key.includes('layout')) return '专业制图'
  if (key.includes('report') || key.includes('docx') || key.includes('brief')) return '报告生成'
  if (key.includes('llm') || key.includes('qwen')) return '智能问答'
  if (key.includes('locate') || key.includes('scene')) return '场景定位'
  return fallback
}

function buildPayload(text: string, question?: string, targetMode: 'scope' | 'section' | 'none' = 'scope'): QueryPayload {
  const payload: QueryPayload = {
    text,
    route: activeRoute.value || 'R1',
  }
  let target: string | null = null
  if (targetMode === 'scope') {
    target = scopeTargetId.value
  } else if (targetMode === 'section') {
    const section = selectedSection.value
    target = section && section.route === activeRoute.value ? section.id : null
  }
  if (target) payload.target = target
  if (question) payload.question = question
  return payload
}

async function scrollResponseIntoView() {
  await nextTick()
  const dock = responseDock.value
  if (!dock) return
  const reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches
  dock.scrollIntoView({ block: 'nearest', behavior: reduce ? 'auto' : 'smooth' })
}

function applyQuerySuccess(request: RequestDescriptor, response: QueryResponse) {
  const data = scene.value
  lastResult.value = response
  lastActionKind.value = request.kind

  let nextTargets = data ? canonicalTargets(data, response.targets) : [...response.targets]
  if (request.kind === 'query' && request.payload.question === 'Q01') {
    if (!nextTargets.some((id) => objectExists(id))) {
      nextTargets = [...new Set([...nextTargets, 'portal'])]
    }
  }

  const firstKnown = nextTargets.find((id) => objectExists(id))
  if (firstKnown) {
    selectTarget(firstKnown)
  } else if (request.kind === 'query' && request.payload.question === 'Q01') {
    selectedId.value = 'portal'
  }

  if (nextTargets.length === 0 && selectedId.value) nextTargets = [selectedId.value]
  targets.value = nextTargets
}

async function runQueryRequest(request: RequestDescriptor) {
  if (!scene.value || isBusy.value) return
  if (queryAbort) queryAbort.abort()
  const controller = new AbortController()
  queryAbort = controller
  const requestId = ++querySequence
  lastRequest.value = request
  lastResult.value = null
  queryError.value = ''
  queryInputError.value = ''
  pendingKind.value = request.kind
  pendingText.value = request.pendingText
  lastQuickCode.value = request.quickCode
  void scrollResponseIntoView()

  try {
    const response = await fetchWithTimeout(
      '/api/query',
      {
        method: 'POST',
        headers: {
          Accept: 'application/json',
          'Content-Type': 'application/json',
        },
        body: JSON.stringify(request.payload),
      },
      controller,
      150000,
      '请求处理超时，请稍后重试；制图与报告可能需要更长时间。',
    )
    if (!response.ok) {
      throw new Error(
        await readFailureMessage(
          response,
          request.kind === 'query' ? '问答服务暂时不可用' : '成果生成服务暂时不可用',
        ),
      )
    }
    let raw: unknown
    try {
      raw = await response.json()
    } catch {
      throw new Error('服务返回的内容无法解析，请稍后重试。')
    }
    if (requestId !== querySequence || unmounted) return
    const normalized = normalizeQueryResponse(raw)
    applyQuerySuccess(request, normalized)
    void scrollResponseIntoView()
  } catch (error) {
    if (requestId !== querySequence || unmounted) return
    if (isAbortError(error)) return
    queryError.value = error instanceof Error ? error.message : '请求未完成，请稍后重试。'
    void scrollResponseIntoView()
  } finally {
    if (requestId === querySequence) {
      pendingKind.value = null
      pendingText.value = ''
      queryAbort = null
    }
  }
}

function askFixed(question: QuickQuestion) {
  if (!scene.value || isBusy.value) return
  queryInputError.value = ''
  if (question.code === 'Q06') {
    const section = selectedSection.value
    if (!section || section.route !== activeRoute.value) {
      lastRequest.value = null
      queryError.value = ''
      queryInputError.value = '请先选中当前路线内的一个已测断面，再询问净宽和净高。'
      return
    }
  }
  void runQueryRequest({
    payload: buildPayload(question.full, question.code),
    kind: 'query',
    pendingText: `正在查询 ${question.code}`,
    quickCode: question.code,
  })
}

function submitFreeText() {
  if (!scene.value || isBusy.value) return
  const text = queryText.value.trim()
  if (!text) {
    queryInputError.value = '请输入问题内容。'
    return
  }
  queryInputError.value = ''
  void runQueryRequest({
    payload: buildPayload(text),
    kind: 'query',
    pendingText: '正在理解问题',
    quickCode: '',
  })
}

function requestTemplate(template: TemplateId) {
  if (!scene.value || isBusy.value) return
  const routeName = activeRouteData.value?.name ?? '当前'
  let text = ''
  if (template === 'M01') {
    text = '请使用 M01 井上下综合平面图模板，绘制本期井上下综合平面图并导出 PDF。'
  } else if (template === 'M02') {
    const section = selectedSection.value && selectedSection.value.route === activeRoute.value ? selectedSection.value : null
    text = section
      ? `请使用 M02 巷道断面位置图模板，标出重点断面 ${section.id}，绘制${routeName}巷道断面位置图并导出 PDF。`
      : `请使用 M02 巷道断面位置图模板，绘制${routeName}已测断面的位置图并导出 PDF。`
  } else {
    text = '请使用 M03 地表热异常分布图模板，绘制本期地表热异常分布图并导出 PDF。'
  }
  const action = TEMPLATE_ACTIONS.find((item) => item.id === template)
  void runQueryRequest({
    payload: buildPayload(text, undefined, template === 'M02' ? 'section' : 'none'),
    kind: 'map',
    pendingText: `正在生成 ${action?.name ?? '专题图'}`,
    quickCode: '',
  })
}

function requestReport(withMap: boolean) {
  if (!scene.value || isBusy.value) return
  const text = withMap
    ? '请根据以上结果出一份带位置图的净空分析报告。'
    : '请根据以上结果写一份简报，不新增专题图。'
  void runQueryRequest({
    payload: buildPayload(text),
    kind: 'report',
    pendingText: withMap ? '正在生成图文报告' : '正在生成文字简报',
    quickCode: '',
  })
}

function retryLast() {
  if (lastRequest.value && !isBusy.value) void runQueryRequest(lastRequest.value)
}

function setView(nextView: ViewMode) {
  if (!scene.value || sceneLoading.value) return
  view.value = nextView
}

function setWorkMode(nextMode: WorkMode) {
  if (!scene.value || sceneLoading.value) return
  if (nextMode === '二维') hasOpened2D.value = true
  workMode.value = nextMode
}

function retrySceneRender() {
  sceneRenderKey.value += 1
}

function handleFullscreenChange() {
  isFullscreen.value = Boolean(document.fullscreenElement)
}

async function toggleFullscreen() {
  try {
    if (document.fullscreenElement) {
      await document.exitFullscreen()
    } else {
      await document.documentElement.requestFullscreen()
    }
  } catch {
    // 全屏不可用不应阻断工作台的其他操作。
  }
}

function answerTitle(): string {
  if (lastActionKind.value === 'map') return '制图结果'
  if (lastActionKind.value === 'report') return '报告结果'
  return '回答结果'
}

function answerIcon(): IconName {
  if (lastActionKind.value === 'map') return 'map'
  if (lastActionKind.value === 'report') return 'document'
  return 'spark'
}

function loadingDetail(): string {
  if (pendingKind.value === 'query') return '正在读取当前范围内的实测数据…'
  return '正在按需整理成果，文件生成后会自动出现在这里。'
}

onMounted(() => {
  document.addEventListener('fullscreenchange', handleFullscreenChange)
  void loadScene()
})

watch([selectedId, activeRoute], () => {
  queryInputError.value = ''
})

onBeforeUnmount(() => {
  unmounted = true
  document.removeEventListener('fullscreenchange', handleFullscreenChange)
  if (sceneAbort) sceneAbort.abort()
  if (queryAbort) queryAbort.abort()
  querySequence += 1
})
</script>

<template>
  <div class="app-shell">
    <header class="topbar">
      <div class="brand">
        <span class="brand-mark" aria-hidden="true">
          <UiIcon name="arch" :size="25" />
        </span>
        <div class="brand-copy">
          <h1>模拟矿井空间信息平台</h1>
          <p>地面与地下空间 · 一体化查询</p>
        </div>
        <div class="header-badges" aria-label="数据版本信息">
          <span
            class="demo-badge"
            :class="{ 'is-live': scene && !scene.demo, 'is-loading': !scene }"
          >
            <i aria-hidden="true"></i>
            {{ datasetBadgeLabel }}
          </span>
          <span v-if="scene" class="epoch-badge">
            <span>数据期次</span>
            <strong>{{ scene.epoch || '未注明' }}</strong>
          </span>
        </div>
      </div>

      <div class="top-controls">
        <div class="control-group">
          <span class="group-label">视角</span>
          <div class="segmented view-segment" role="group" aria-label="场景视角">
            <button
              v-for="item in VIEW_OPTIONS"
              :key="item.value"
              type="button"
              :class="{ 'is-active': view === item.value }"
              :aria-pressed="view === item.value"
              :disabled="!scene"
              @click="setView(item.value)"
            >
              {{ item.label }}
            </button>
          </div>
        </div>

        <div class="control-group">
          <span class="group-label">视图</span>
          <div class="segmented mode-segment" role="group" aria-label="主视图类型">
            <button
              v-for="item in WORK_OPTIONS"
              :key="item.value"
              type="button"
              :class="{ 'is-active': workMode === item.value }"
              :aria-pressed="workMode === item.value"
              :disabled="!scene"
              @click="setWorkMode(item.value)"
            >
              <UiIcon :name="item.icon" :size="15" />
              <span>{{ item.label }}</span>
            </button>
          </div>
        </div>

        <button
          v-if="canFullscreen"
          type="button"
          class="fullscreen-button"
          :title="isFullscreen ? '退出全屏' : '进入全屏'"
          :aria-label="isFullscreen ? '退出全屏' : '进入全屏'"
          @click="toggleFullscreen"
        >
          <UiIcon :name="isFullscreen ? 'fullscreen-exit' : 'fullscreen'" :size="16" />
          <span>{{ isFullscreen ? '退出全屏' : '全屏' }}</span>
        </button>
      </div>
    </header>

    <main class="workspace">
      <section class="visual-column" aria-label="空间视图与剖面分析">
        <div class="stage-card">
          <div v-if="sceneLoading" class="stage-state" role="status" aria-live="polite">
            <span class="state-spinner" aria-hidden="true"></span>
            <strong>正在载入矿井场景</strong>
            <p>连接本地数据服务，准备三维场景与二维平面图…</p>
          </div>

          <div v-else-if="sceneError" class="stage-state is-error" role="alert">
            <span class="state-icon"><UiIcon name="warning" :size="24" /></span>
            <strong>场景数据加载失败</strong>
            <p>{{ sceneError }}</p>
            <button type="button" class="state-retry" @click="loadScene">
              <UiIcon name="refresh" :size="15" />
              重新加载
            </button>
          </div>

          <template v-else-if="scene">
            <div class="stage-layer scene-layer" v-show="workMode === '三维'" aria-label="三维矿井场景">
              <SceneBoundary :key="sceneRenderKey" @retry="retrySceneRender">
                <MineScene
                  class="mine-scene"
                  :data="scene"
                  :targets="targets"
                  :view="view"
                  @select="handleSceneSelect"
                />
              </SceneBoundary>
            </div>

            <div v-if="hasOpened2D" class="stage-layer plan-layer" v-show="workMode === '二维'" aria-label="二维矿井平面图">
              <PlanMap
                :data="scene"
                :selected-id="selectedId"
                :targets="targets"
                :active-route="activeRoute"
                @select="handleSceneSelect"
              />
            </div>

            <div class="stage-caption" aria-live="polite">
              <span class="caption-kicker">{{ workMode === '三维' ? '三维场景' : '二维平面' }}</span>
              <span class="caption-divider" aria-hidden="true"></span>
              <span class="caption-detail">{{ currentViewHint }}</span>
            </div>

            <div v-if="workMode === '三维'" class="stage-hint">
              <span class="hint-dot" aria-hidden="true"></span>
              点击场景对象查看详情
            </div>
          </template>
        </div>

        <AnalysisPanel
          v-if="scene"
          :data="scene"
          :selected-id="selectedId"
          :active-route="activeRoute"
          :targets="targets"
          @select="handleSceneSelect"
        />
      </section>

      <aside ref="sidePanel" class="side-panel scroll-slim" aria-label="对象信息与智能问答">
        <template v-if="scene">
          <section class="selection-panel" aria-label="选中对象信息">
            <div class="panel-eyebrow-row">
              <span class="eyebrow">选中对象</span>
              <span v-if="selectionInfo" class="linked-badge">
                <UiIcon name="locate" :size="12" />
                多视图联动
              </span>
            </div>

            <div v-if="selectionInfo" class="object-card">
              <div class="object-main">
                <span class="object-icon" :class="`kind-${selectionKind}`">
                  <UiIcon :name="selectionInfo.icon" :size="20" />
                </span>
                <div class="object-title">
                  <span class="object-eyebrow">{{ selectionInfo.eyebrow }}</span>
                  <h2>{{ selectionInfo.title }}</h2>
                  <p>{{ selectionInfo.subtitle }}</p>
                </div>
              </div>

              <dl v-if="selectionInfo.metrics.length > 0" class="object-metrics" :class="`cols-${selectionInfo.columns}`">
                <div
                  v-for="metric in selectionInfo.metrics"
                  :key="metric.label"
                  class="metric"
                  :class="[metric.tone && metric.tone !== 'default' ? `is-${metric.tone}` : '', { 'is-text': metric.text }]"
                >
                  <dt>{{ metric.label }}</dt>
                  <dd>
                    <strong>{{ metric.value }}</strong>
                    <span v-if="metric.unit">{{ metric.unit }}</span>
                  </dd>
                </div>
              </dl>

              <div v-if="selectionInfo.coordinates" class="coordinate-row">
                <span class="coordinate-label">局部坐标</span>
                <div class="coordinate-values">
                  <span><b>东</b>{{ formatNumber(selectionInfo.coordinates[0], 2) }} 米</span>
                  <span><b>北</b>{{ formatNumber(selectionInfo.coordinates[1], 2) }} 米</span>
                  <span><b>高</b>{{ formatNumber(selectionInfo.coordinates[2], 2) }} 米</span>
                </div>
              </div>
            </div>

            <div v-else class="selection-empty">
              <span class="empty-icon"><UiIcon name="pin" :size="19" /></span>
              <strong>尚未选中对象</strong>
              <p>在三维场景或二维平面图中，点击拱门、巷道、断面或测温点查看属性。</p>
            </div>

            <div v-if="targets.length > 1" class="target-strip" aria-label="本次查询定位对象">
              <div class="target-caption">
                <UiIcon name="locate" :size="13" />
                本次查询定位 {{ targets.length }} 个对象
              </div>
              <div class="target-chips">
                <button
                  v-for="id in targets"
                  :key="id"
                  type="button"
                  class="target-chip"
                  :class="{ 'is-active': resolveSceneId(scene, id) === selectedId }"
                  :title="`查看 ${id}`"
                  @click="selectResultTarget(id)"
                >
                  {{ targetChipLabel(id) }}
                </button>
              </div>
            </div>
          </section>

          <section class="qa-section" aria-label="智能问答">
            <div class="qa-heading">
              <div class="qa-title">
                <span class="qa-title-icon"><UiIcon name="spark" :size="16" /></span>
                <div class="qa-title-copy">
                  <strong>智能问答</strong>
                </div>
              </div>
              <span class="qa-state" :class="{ 'is-busy': isBusy }" :title="qaStateText">
                <i aria-hidden="true"></i>
                {{ qaStateText }}
              </span>
            </div>

            <div class="query-scope">
              <label for="route-scope" class="scope-label">
                <UiIcon name="map" :size="13" />
                查询范围
              </label>
              <div class="scope-controls">
                <span class="select-wrap">
                  <select id="route-scope" v-model="activeRoute" :disabled="isBusy || scene.routes.length === 0">
                    <option v-for="route in scene.routes" :key="route.id" :value="route.id">
                      {{ route.name }} · {{ route.id }}
                    </option>
                    <option v-if="scene.routes.length === 0" value="R1">主巷 · R1</option>
                  </select>
                  <UiIcon name="chevron" :size="14" class="select-chevron" />
                </span>
                <span
                  class="context-chip"
                  :class="{ 'is-warning': scopeHasWarning }"
                  :title="scopeTargetId ? `当前上下文对象：${scopeTargetId}` : scopeTargetLabel"
                >
                  <UiIcon :name="scopeTargetId ? 'pin' : 'locate'" :size="12" />
                  <span>{{ scopeTargetLabel }}</span>
                </span>
              </div>
            </div>

            <div class="quick-grid" aria-label="八个固定问题">
              <button
                v-for="question in QUICK_QUESTIONS"
                :key="question.code"
                type="button"
                class="quick-question"
                :class="{ 'is-active': lastQuickCode === question.code }"
                :disabled="isBusy"
                :title="`${question.full} ${question.hint}`"
                :aria-label="`${question.code} ${question.full}`"
                @click="askFixed(question)"
              >
                <span class="quick-code">{{ question.code }}</span>
                <span class="quick-label">{{ question.label }}</span>
              </button>
            </div>

            <form class="ask-form" @submit.prevent="submitFreeText">
              <div class="ask-input-wrap" :class="{ 'has-error': Boolean(queryInputError) }">
                <UiIcon name="spark" :size="15" class="input-icon" />
                <label for="ask-input" class="sr-only">输入问题</label>
                <input
                  id="ask-input"
                  v-model="queryText"
                  type="text"
                  maxlength="240"
                  autocomplete="off"
                  placeholder="输入问题，例如：哪个已测断面最窄？"
                  :disabled="isBusy"
                  @input="queryInputError = ''"
                />
                <button
                  type="submit"
                  class="send-button"
                  :disabled="isBusy || !queryText.trim()"
                  aria-label="发送问题"
                  title="发送问题"
                >
                  <UiIcon name="send" :size="16" />
                </button>
              </div>
              <p class="model-data-note">
                配置 DeepSeek API 后，问题和必要统计摘要会发送至 DeepSeek。
              </p>
              <p v-if="queryInputError" class="input-error" role="alert">{{ queryInputError }}</p>
            </form>

            <div ref="responseDock" class="response-dock" aria-live="polite">
              <div v-if="isBusy" class="query-loading" role="status">
                <span class="spinner" aria-hidden="true"></span>
                <div>
                  <strong>{{ pendingText }}</strong>
                  <p>{{ loadingDetail() }}</p>
                </div>
              </div>

              <div v-else-if="queryError" class="query-error" role="alert">
                <UiIcon name="warning" :size="17" />
                <div class="query-error-copy">
                  <strong>本次请求未完成</strong>
                  <p>{{ queryError }}</p>
                </div>
                <button
                  v-if="lastRequest"
                  type="button"
                  class="retry-button"
                  title="重试上一次请求"
                  @click="retryLast"
                >
                  重试
                </button>
              </div>

              <article v-else-if="lastResult" class="answer-card">
                <div class="answer-head">
                  <span class="answer-title">
                    <UiIcon :name="answerIcon()" :size="15" />
                    {{ answerTitle() }}
                  </span>
                  <span class="mode-chip" :title="`服务模式：${qaStateText}`">{{ modeLabel(lastResult.mode, lastActionKind) }}</span>
                </div>

                <p class="answer-text">{{ lastResult.answer }}</p>

                <div v-if="lastResult.files.length > 0" class="result-files">
                  <div class="files-heading">
                    <span>本次生成文件</span>
                    <span>{{ lastResult.files.length }} 项</span>
                  </div>
                  <a
                    v-for="file in lastResult.files"
                    :key="`${file.name}-${file.url}`"
                    class="file-link"
                    :href="safeFileUrl(file.url)"
                    target="_blank"
                    rel="noopener noreferrer"
                    :title="`打开或下载 ${file.name}`"
                  >
                    <span class="file-kind">{{ fileExtension(file.name) }}</span>
                    <span class="file-name">{{ file.name }}</span>
                    <UiIcon name="download" :size="15" />
                  </a>
                </div>
                <div v-else class="no-file-note">
                  <UiIcon name="document" :size="13" />
                  <span>{{ lastActionKind === 'query' ? '本次仅作答，未生成文件' : '本次结果未附带文件，请查看上方说明' }}</span>
                </div>
              </article>
            </div>

            <section class="delivery-section" aria-label="按需制图与报告">
              <div class="delivery-heading">
                <div class="delivery-title">
                  <strong>按需制图与报告</strong>
                  <span>3 套独立模板</span>
                </div>
              </div>
              <p class="file-policy">
                <UiIcon name="document" :size="12" />
                普通问答不生成文件，出图与报告仅在主动点击后执行
              </p>

              <div class="template-list">
                <button
                  v-for="template in TEMPLATE_ACTIONS"
                  :key="template.id"
                  type="button"
                  class="template-button"
                  :disabled="isBusy"
                  :title="`使用 ${template.id} ${template.name}模板出图`"
                  @click="requestTemplate(template.id)"
                >
                  <span class="template-code">{{ template.id }}</span>
                  <span class="template-copy">
                    <strong>{{ template.name }}</strong>
                    <small>{{ template.summary }}</small>
                  </span>
                  <UiIcon name="arrow" :size="15" />
                </button>
              </div>

              <div class="report-actions">
                <button
                  type="button"
                  class="report-button is-primary"
                  :disabled="isBusy"
                  title="生成带位置图的净空分析报告"
                  @click="requestReport(true)"
                >
                  <UiIcon name="document" :size="17" />
                  <span>
                    <strong>生成图文报告</strong>
                    <small>含位置图与实测结果</small>
                  </span>
                </button>
                <button
                  type="button"
                  class="report-button"
                  :disabled="isBusy"
                  title="生成不带新增专题图的文字简报"
                  @click="requestReport(false)"
                >
                  <UiIcon name="briefing" :size="17" />
                  <span>
                    <strong>文字简报</strong>
                    <small>不新增专题图</small>
                  </span>
                </button>
              </div>
              <p class="delivery-note">每次点击后按当前查询范围重新取数并生成文件，不覆盖历史成果。</p>
            </section>
          </section>
        </template>

        <template v-else>
          <section class="selection-panel" aria-label="选中对象信息">
            <div class="panel-eyebrow-row">
              <span class="eyebrow">选中对象</span>
            </div>
            <div class="selection-empty" :class="{ 'is-error': Boolean(sceneError) }">
              <span class="empty-icon">
                <UiIcon :name="sceneError ? 'warning' : 'pin'" :size="19" />
              </span>
              <strong>{{ sceneError ? '对象信息暂不可用' : '正在准备场景数据' }}</strong>
              <p>{{ sceneError ? '请先重新加载场景，随后可选择对象查看属性。' : '场景载入后，可在这里查看选中对象的详细信息。' }}</p>
            </div>
          </section>
          <section class="qa-section is-placeholder" aria-label="智能问答">
            <div class="qa-heading">
              <div class="qa-title">
                <span class="qa-title-icon"><UiIcon name="spark" :size="16" /></span>
                <div class="qa-title-copy"><strong>智能问答</strong></div>
              </div>
              <span class="qa-state"><i aria-hidden="true"></i>{{ sceneError ? '服务待连接' : '准备中' }}</span>
            </div>
            <p class="placeholder-note">{{ sceneError ? '场景数据就绪后，可使用 8 个固定问题、自然语言提问、模板出图与报告。' : '正在准备查询范围与快捷问题…' }}</p>
          </section>
        </template>
      </aside>
    </main>
  </div>
</template>

<style scoped>
.app-shell {
  position: relative;
  display: flex;
  width: 100%;
  height: 100dvh;
  min-height: 0;
  flex-direction: column;
  overflow: hidden;
}

.topbar {
  display: flex;
  height: 66px;
  flex: 0 0 66px;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 0 18px;
  border-bottom: 1px solid rgba(132, 179, 201, 0.12);
  background:
    linear-gradient(180deg, rgba(15, 37, 56, 0.72), rgba(7, 21, 35, 0.42)),
    rgba(6, 17, 30, 0.58);
}

.brand {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: 11px;
}

.brand-mark {
  display: grid;
  width: 39px;
  height: 39px;
  flex: 0 0 auto;
  place-items: center;
  color: #7cf5e0;
  border: 1px solid rgba(78, 231, 207, 0.3);
  border-radius: 12px;
  background:
    linear-gradient(145deg, rgba(62, 224, 197, 0.2), rgba(23, 87, 108, 0.24)),
    #0d283a;
  box-shadow: inset 0 1px 0 rgba(214, 255, 249, 0.08);
}

.brand-copy {
  min-width: 0;
}

.brand-copy h1 {
  color: #f0f9fb;
  font-size: 19px;
  font-weight: 600;
  letter-spacing: 0.025em;
  line-height: 1.3;
  white-space: nowrap;
}

.brand-copy p {
  margin-top: 1px;
  color: var(--text-3);
  font-size: 10.5px;
  letter-spacing: 0.08em;
  line-height: 1.4;
  white-space: nowrap;
}

.header-badges {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: 7px;
  margin-left: 10px;
}

.demo-badge {
  display: inline-flex;
  flex: 0 0 auto;
  align-items: center;
  gap: 6px;
  padding: 4px 9px;
  border: 1px solid rgba(255, 189, 105, 0.23);
  border-radius: 999px;
  background: rgba(255, 189, 105, 0.08);
  color: #ffd59e;
  font-size: 11px;
  line-height: 1.35;
  white-space: nowrap;
}

.demo-badge i {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--amber);
  box-shadow: 0 0 0 3px rgba(255, 189, 105, 0.12);
  animation: soft-pulse 2.6s ease-in-out infinite;
}

.demo-badge.is-live {
  border-color: rgba(62, 224, 197, 0.24);
  background: rgba(62, 224, 197, 0.08);
  color: var(--accent-strong);
}

.demo-badge.is-live i {
  background: var(--accent);
  box-shadow: 0 0 0 3px rgba(62, 224, 197, 0.12);
}

.demo-badge.is-loading {
  border-color: var(--line);
  background: rgba(90, 124, 145, 0.08);
  color: var(--text-3);
}

.demo-badge.is-loading i {
  background: var(--text-3);
  box-shadow: none;
}

.epoch-badge {
  display: inline-flex;
  flex: 0 0 auto;
  align-items: baseline;
  gap: 6px;
  padding: 4px 9px;
  border: 1px solid rgba(132, 179, 201, 0.13);
  border-radius: 999px;
  background: rgba(8, 24, 40, 0.46);
  color: var(--text-3);
  font-size: 10.5px;
  line-height: 1.35;
  white-space: nowrap;
}

.epoch-badge strong {
  color: var(--text-2);
  font-size: 11px;
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  letter-spacing: 0.02em;
}

.top-controls {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  gap: 10px;
}

.control-group {
  display: flex;
  align-items: center;
  gap: 6px;
}

.group-label {
  color: var(--text-3);
  font-size: 10.5px;
  white-space: nowrap;
}

.segmented {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 3px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: rgba(5, 17, 29, 0.52);
}

.segmented button {
  display: inline-flex;
  height: 29px;
  align-items: center;
  justify-content: center;
  gap: 5px;
  padding: 0 11px;
  border-radius: 7px;
  color: var(--text-2);
  font-size: 12px;
  line-height: 1;
  white-space: nowrap;
  transition:
    color 0.16s ease,
    background 0.16s ease,
    box-shadow 0.16s ease;
}

.segmented button:hover:not(:disabled) {
  background: rgba(68, 130, 156, 0.15);
  color: var(--text-1);
}

.segmented button.is-active {
  color: #e6fff9;
  background: linear-gradient(180deg, rgba(40, 103, 116, 0.6), rgba(25, 72, 91, 0.5));
  box-shadow: inset 0 0 0 1px rgba(104, 225, 208, 0.19);
}

.view-segment button.is-active {
  color: #c9fff4;
  background: linear-gradient(180deg, rgba(37, 104, 104, 0.55), rgba(25, 73, 83, 0.48));
}

.segmented button:disabled {
  opacity: 0.4;
}

.fullscreen-button {
  display: inline-flex;
  height: 37px;
  align-items: center;
  gap: 6px;
  padding: 0 10px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: rgba(8, 23, 38, 0.44);
  color: var(--text-2);
  font-size: 12px;
  line-height: 1;
  white-space: nowrap;
  transition:
    color 0.16s ease,
    border-color 0.16s ease,
    background 0.16s ease;
}

.fullscreen-button:hover {
  border-color: rgba(62, 224, 197, 0.3);
  background: rgba(62, 224, 197, 0.07);
  color: var(--accent-strong);
}

.workspace {
  display: grid;
  min-height: 0;
  flex: 1 1 auto;
  grid-template-columns: minmax(0, 1fr) 372px;
  gap: 12px;
  padding: 12px 16px 16px;
}

.visual-column {
  display: flex;
  min-width: 0;
  min-height: 0;
  flex-direction: column;
  gap: 10px;
}

.stage-card {
  position: relative;
  min-height: 0;
  flex: 1 1 auto;
  overflow: hidden;
  border: 1px solid rgba(128, 183, 202, 0.18);
  border-radius: var(--radius-lg);
  background:
    radial-gradient(960px 560px at 55% 43%, rgba(24, 70, 87, 0.25), transparent 68%),
    linear-gradient(155deg, #0a1b2d 0%, #071626 56%, #06121f 100%);
  box-shadow: var(--shadow-panel);
}

.stage-layer {
  position: absolute;
  inset: 0;
  min-height: 0;
}

.stage-layer :deep(.mine-scene) {
  width: 100%;
  height: 100%;
  min-height: 0;
}

.stage-caption {
  position: absolute;
  top: 14px;
  left: 15px;
  z-index: 15;
  display: flex;
  max-width: calc(100% - 30px);
  align-items: center;
  gap: 8px;
  padding: 6px 10px;
  border: 1px solid rgba(127, 180, 199, 0.17);
  border-radius: 8px;
  background: rgba(6, 19, 32, 0.74);
  box-shadow: 0 6px 20px rgba(0, 7, 16, 0.14);
  color: var(--text-2);
  font-size: 11px;
  line-height: 1.35;
  backdrop-filter: blur(12px);
  pointer-events: none;
}

.caption-kicker {
  color: #c6f6ee;
  font-weight: 600;
  letter-spacing: 0.04em;
  white-space: nowrap;
}

.caption-divider {
  width: 1px;
  height: 11px;
  background: rgba(151, 194, 209, 0.28);
}

.caption-detail {
  overflow: hidden;
  color: var(--text-3);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.stage-hint {
  position: absolute;
  bottom: 15px;
  left: 16px;
  z-index: 13;
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 6px 10px;
  border: 1px solid rgba(127, 180, 199, 0.14);
  border-radius: 8px;
  background: rgba(6, 19, 32, 0.7);
  color: var(--text-2);
  font-size: 11px;
  line-height: 1.35;
  backdrop-filter: blur(10px);
  pointer-events: none;
}

.hint-dot {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--accent);
  box-shadow: 0 0 0 3px rgba(62, 224, 197, 0.12);
}

.stage-state {
  position: absolute;
  inset: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 24px;
  color: var(--text-2);
  text-align: center;
}

.stage-state strong {
  color: var(--text-1);
  font-size: 15px;
  font-weight: 600;
}

.stage-state p {
  max-width: 430px;
  color: var(--text-3);
  font-size: 12px;
  line-height: 1.65;
}

.state-spinner {
  width: 26px;
  height: 26px;
  margin-bottom: 3px;
  border: 2px solid rgba(97, 219, 204, 0.2);
  border-top-color: var(--accent);
  border-radius: 50%;
  animation: spin 0.9s linear infinite;
}

.state-icon {
  display: grid;
  width: 48px;
  height: 48px;
  margin-bottom: 3px;
  place-items: center;
  color: var(--amber);
  border: 1px solid rgba(255, 189, 105, 0.24);
  border-radius: 13px;
  background: var(--amber-soft);
}

.stage-state.is-error p {
  max-width: 480px;
  color: #c8abb0;
  overflow-wrap: anywhere;
}

.state-retry {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin-top: 8px;
  padding: 8px 14px;
  border: 1px solid rgba(62, 224, 197, 0.3);
  border-radius: 8px;
  background: rgba(62, 224, 197, 0.08);
  color: var(--accent-strong);
  font-size: 12px;
  transition:
    border-color 0.16s ease,
    background 0.16s ease;
}

.state-retry:hover {
  border-color: rgba(62, 224, 197, 0.52);
  background: rgba(62, 224, 197, 0.14);
}

.side-panel {
  min-height: 0;
  overflow-x: hidden;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: 14px;
  border: 1px solid rgba(128, 182, 201, 0.16);
  border-radius: var(--radius-lg);
  background:
    linear-gradient(160deg, rgba(20, 48, 68, 0.35), transparent 40%),
    rgba(8, 23, 39, 0.86);
  box-shadow: var(--shadow-panel);
}

.panel-eyebrow-row {
  display: flex;
  height: 21px;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 8px;
}

.eyebrow {
  color: var(--text-3);
  font-size: 11px;
  font-weight: 500;
  letter-spacing: 0.09em;
}

.linked-badge {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  color: #78cdbf;
  font-size: 10px;
  white-space: nowrap;
}

.object-card {
  position: relative;
  overflow: hidden;
  padding: 13px 13px 11px;
  border: 1px solid rgba(108, 179, 196, 0.17);
  border-radius: 12px;
  background:
    linear-gradient(145deg, rgba(25, 61, 80, 0.48), rgba(10, 29, 46, 0.45) 64%),
    rgba(8, 23, 39, 0.44);
}

.object-main {
  display: flex;
  min-width: 0;
  align-items: flex-start;
  gap: 10px;
}

.object-icon {
  display: grid;
  width: 37px;
  height: 37px;
  flex: 0 0 auto;
  place-items: center;
  color: var(--accent-strong);
  border: 1px solid rgba(62, 224, 197, 0.22);
  border-radius: 10px;
  background: rgba(62, 224, 197, 0.085);
}

.object-icon.kind-temp {
  color: var(--amber);
  border-color: rgba(255, 189, 105, 0.22);
  background: rgba(255, 189, 105, 0.085);
}

.object-icon.kind-route {
  color: #89d5ed;
  border-color: rgba(111, 188, 222, 0.22);
  background: rgba(99, 169, 204, 0.085);
}

.object-title {
  min-width: 0;
  flex: 1;
}

.object-eyebrow {
  display: block;
  margin-bottom: 1px;
  color: #76d9ca;
  font-size: 10px;
  letter-spacing: 0.04em;
  line-height: 1.3;
}

.object-title h2 {
  overflow: hidden;
  color: #f0f9fb;
  font-size: 17px;
  font-weight: 600;
  letter-spacing: 0.01em;
  line-height: 1.3;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.object-title p {
  margin-top: 3px;
  overflow: hidden;
  color: var(--text-3);
  font-size: 11px;
  line-height: 1.45;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.object-metrics {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 7px;
  margin-top: 11px;
}

.object-metrics.cols-3 {
  grid-template-columns: repeat(3, minmax(0, 1fr));
}

.metric {
  min-width: 0;
  padding: 7px 8px 6px;
  border: 1px solid rgba(126, 175, 195, 0.12);
  border-radius: 8px;
  background: rgba(5, 18, 31, 0.36);
}

.metric dt {
  margin-bottom: 2px;
  overflow: hidden;
  color: var(--text-3);
  font-size: 10px;
  line-height: 1.35;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.metric dd {
  display: flex;
  min-width: 0;
  align-items: baseline;
  gap: 3px;
  color: var(--text-1);
  font-size: 15px;
  font-variant-numeric: tabular-nums;
  line-height: 1.35;
  white-space: nowrap;
}

.metric dd strong {
  overflow: hidden;
  font-weight: 600;
  text-overflow: ellipsis;
}

.metric dd span {
  flex: 0 0 auto;
  color: var(--text-3);
  font-size: 10px;
  font-weight: 400;
}

.metric.is-accent dd {
  color: #7af3e0;
}

.metric.is-warn dd {
  color: #ffd18a;
}

.metric.is-text dd {
  font-size: 12px;
  font-weight: 500;
  line-height: 1.45;
  white-space: normal;
}

.metric.is-text dd strong {
  font-weight: 500;
  overflow-wrap: anywhere;
}

.coordinate-row {
  display: flex;
  align-items: flex-start;
  gap: 9px;
  margin-top: 9px;
  padding-top: 8px;
  border-top: 1px solid rgba(127, 177, 195, 0.11);
}

.coordinate-label {
  flex: 0 0 auto;
  color: var(--text-3);
  font-size: 10px;
  line-height: 1.55;
  white-space: nowrap;
}

.coordinate-values {
  display: flex;
  min-width: 0;
  flex: 1;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 2px 9px;
  color: var(--text-2);
  font-size: 10.5px;
  font-variant-numeric: tabular-nums;
  line-height: 1.55;
  white-space: nowrap;
}

.coordinate-values b {
  margin-right: 3px;
  color: #78dac9;
  font-weight: 500;
}

.selection-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 5px;
  padding: 25px 18px 26px;
  border: 1px dashed rgba(124, 178, 198, 0.21);
  border-radius: 12px;
  background: rgba(7, 22, 36, 0.3);
  text-align: center;
}

.empty-icon {
  display: grid;
  width: 37px;
  height: 37px;
  margin-bottom: 2px;
  place-items: center;
  color: #85c6c2;
  border: 1px solid rgba(103, 184, 192, 0.2);
  border-radius: 11px;
  background: rgba(62, 224, 197, 0.06);
}

.selection-empty.is-error .empty-icon {
  color: var(--amber);
  border-color: rgba(255, 189, 105, 0.22);
  background: var(--amber-soft);
}

.selection-empty strong {
  color: var(--text-2);
  font-size: 12px;
  font-weight: 600;
}

.selection-empty p {
  max-width: 278px;
  color: var(--text-3);
  font-size: 11px;
  line-height: 1.65;
}

.target-strip {
  margin-top: 9px;
  padding: 8px 9px 9px;
  border: 1px dashed rgba(255, 205, 122, 0.24);
  border-radius: 10px;
  background: rgba(255, 189, 105, 0.04);
}

.target-caption {
  display: flex;
  align-items: center;
  gap: 5px;
  margin-bottom: 6px;
  color: #dabb8e;
  font-size: 10.5px;
  line-height: 1.4;
}

.target-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}

.target-chip {
  max-width: 100%;
  padding: 4px 8px;
  overflow: hidden;
  border: 1px solid rgba(255, 205, 122, 0.2);
  border-radius: 7px;
  background: rgba(255, 189, 105, 0.07);
  color: #f4d8ae;
  font-size: 10.5px;
  line-height: 1.4;
  text-overflow: ellipsis;
  white-space: nowrap;
  transition:
    color 0.16s ease,
    border-color 0.16s ease,
    background 0.16s ease;
}

.target-chip:hover,
.target-chip.is-active {
  border-color: rgba(62, 224, 197, 0.42);
  background: rgba(62, 224, 197, 0.1);
  color: #dcfff8;
}

.qa-section {
  margin-top: 13px;
  padding-top: 13px;
  border-top: 1px solid rgba(132, 179, 201, 0.13);
}

.qa-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 9px;
}

.qa-title {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: 8px;
}

.qa-title-icon {
  display: grid;
  width: 27px;
  height: 27px;
  flex: 0 0 auto;
  place-items: center;
  color: var(--accent);
  border: 1px solid rgba(62, 224, 197, 0.18);
  border-radius: 8px;
  background: rgba(62, 224, 197, 0.075);
}

.qa-title-copy {
  display: flex;
  min-width: 0;
  align-items: baseline;
}

.qa-title-copy strong {
  color: var(--text-1);
  font-size: 14px;
  font-weight: 600;
  letter-spacing: 0.02em;
  white-space: nowrap;
}

.qa-state {
  display: inline-flex;
  min-width: 0;
  max-width: 182px;
  align-items: center;
  gap: 0;
  padding: 4px 8px;
  overflow: hidden;
  border: 1px solid var(--line);
  border-radius: 999px;
  background: rgba(6, 18, 31, 0.42);
  color: var(--text-3);
  font-size: 10px;
  line-height: 1.35;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.qa-state i {
  display: inline-block;
  width: 5px;
  height: 5px;
  flex: 0 0 auto;
  margin-right: 5px;
  border-radius: 50%;
  background: currentColor;
  opacity: 0.75;
}

.qa-state.is-busy {
  border-color: rgba(62, 224, 197, 0.23);
  background: rgba(62, 224, 197, 0.06);
  color: var(--accent-strong);
}

.qa-state.is-busy i {
  animation: soft-pulse 1.2s ease-in-out infinite;
}

.query-scope {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: 8px;
  margin-bottom: 9px;
}

.scope-label {
  display: inline-flex;
  flex: 0 0 auto;
  align-items: center;
  gap: 4px;
  color: var(--text-3);
  font-size: 10.5px;
  line-height: 1.3;
  white-space: nowrap;
}

.scope-controls {
  display: flex;
  min-width: 0;
  flex: 1;
  align-items: center;
  gap: 6px;
}

.select-wrap {
  position: relative;
  display: block;
  width: 108px;
  flex: 0 0 auto;
}

.select-wrap select {
  display: block;
  width: 100%;
  height: 31px;
  padding: 0 25px 0 9px;
  overflow: hidden;
  border: 1px solid rgba(125, 178, 198, 0.18);
  border-radius: 8px;
  outline: none;
  appearance: none;
  background: rgba(5, 18, 31, 0.58);
  color: var(--text-1);
  font-size: 11px;
  line-height: 1.3;
  text-overflow: ellipsis;
  white-space: nowrap;
  cursor: pointer;
  transition: border-color 0.16s ease;
}

.select-wrap select:hover:not(:disabled) {
  border-color: rgba(62, 224, 197, 0.36);
}

.select-wrap select:focus-visible {
  border-color: rgba(62, 224, 197, 0.6);
  outline: 2px solid rgba(62, 224, 197, 0.35);
  outline-offset: 1px;
}

.select-wrap select:disabled {
  cursor: not-allowed;
  opacity: 0.55;
}

.select-wrap select option {
  background: #0e2234;
  color: #eaf6f9;
}

.select-chevron {
  position: absolute;
  top: 50%;
  right: 7px;
  color: var(--text-3);
  pointer-events: none;
  transform: translateY(-50%);
}

.context-chip {
  display: inline-flex;
  min-width: 0;
  flex: 1 1 auto;
  align-items: center;
  justify-content: center;
  gap: 4px;
  padding: 4px 7px;
  overflow: hidden;
  border: 1px solid rgba(105, 185, 191, 0.17);
  border-radius: 7px;
  background: rgba(62, 224, 197, 0.05);
  color: var(--text-2);
  font-size: 10px;
  line-height: 1.35;
  white-space: nowrap;
}

.context-chip > span {
  overflow: hidden;
  text-overflow: ellipsis;
}

.context-chip.is-warning {
  border-color: rgba(255, 189, 105, 0.25);
  background: rgba(255, 189, 105, 0.055);
  color: #dfc198;
}

.quick-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 7px;
}

.quick-question {
  display: flex;
  min-width: 0;
  min-height: 47px;
  flex-direction: column;
  align-items: flex-start;
  justify-content: center;
  gap: 2px;
  padding: 6px 8px;
  overflow: hidden;
  border: 1px solid rgba(124, 175, 195, 0.14);
  border-radius: 9px;
  background: rgba(8, 26, 43, 0.52);
  text-align: left;
  transition:
    border-color 0.16s ease,
    background 0.16s ease,
    transform 0.16s ease;
}

.quick-question:hover:not(:disabled) {
  border-color: rgba(62, 224, 197, 0.34);
  background: rgba(24, 65, 79, 0.42);
  transform: translateY(-1px);
}

.quick-question:disabled {
  opacity: 0.46;
}

.quick-question.is-active {
  border-color: rgba(62, 224, 197, 0.44);
  background: rgba(35, 94, 96, 0.32);
  box-shadow: inset 0 0 0 1px rgba(62, 224, 197, 0.07);
}

.quick-code {
  color: var(--text-3);
  font-size: 9px;
  font-variant-numeric: tabular-nums;
  letter-spacing: 0.04em;
  line-height: 1.25;
}

.quick-question.is-active .quick-code {
  color: var(--accent);
}

.quick-label {
  max-width: 100%;
  overflow: hidden;
  color: var(--text-2);
  font-size: 11px;
  font-weight: 500;
  line-height: 1.35;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.quick-question:hover .quick-label,
.quick-question.is-active .quick-label {
  color: var(--text-1);
}

.ask-form {
  margin-top: 9px;
}

.ask-input-wrap {
  display: flex;
  height: 40px;
  align-items: center;
  gap: 7px;
  padding: 0 5px 0 11px;
  border: 1px solid rgba(121, 181, 198, 0.23);
  border-radius: 10px;
  background: rgba(5, 18, 31, 0.6);
  transition:
    border-color 0.16s ease,
    box-shadow 0.16s ease;
}

.ask-input-wrap:focus-within {
  border-color: rgba(62, 224, 197, 0.5);
  box-shadow: 0 0 0 3px rgba(62, 224, 197, 0.065);
}

.ask-input-wrap.has-error {
  border-color: rgba(255, 145, 140, 0.46);
}

.input-icon {
  flex: 0 0 auto;
  color: var(--accent);
  opacity: 0.82;
}

.ask-input-wrap input {
  width: 100%;
  min-width: 0;
  height: 100%;
  flex: 1;
  padding: 0;
  border: 0;
  outline: 0;
  background: transparent;
  color: var(--text-1);
  font-size: 11.5px;
  line-height: 1.4;
}

.ask-input-wrap input:disabled {
  cursor: not-allowed;
  opacity: 0.58;
}

.send-button {
  display: grid;
  width: 30px;
  height: 30px;
  flex: 0 0 auto;
  place-items: center;
  border-radius: 8px;
  background: linear-gradient(180deg, #70f2dd, #3bd5c1);
  color: #052f2b;
  transition:
    transform 0.16s ease,
    filter 0.16s ease,
    opacity 0.16s ease;
}

.send-button:hover:not(:disabled) {
  filter: brightness(1.07);
  transform: translateY(-1px);
}

.send-button:disabled {
  background: rgba(112, 155, 171, 0.22);
  color: #91adb8;
  opacity: 0.55;
}

.input-error {
  margin-top: 5px;
  color: #ffb0ac;
  font-size: 10.5px;
  line-height: 1.5;
}

.model-data-note {
  margin-top: 5px;
  color: var(--text-3);
  font-size: 10px;
  line-height: 1.55;
}

.response-dock {
  scroll-margin: 10px;
}

.response-dock:not(:empty) {
  margin-top: 9px;
}

.query-loading {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 11px 12px;
  border: 1px solid rgba(62, 224, 197, 0.18);
  border-radius: 11px;
  background: rgba(13, 41, 54, 0.42);
}

.spinner {
  width: 16px;
  height: 16px;
  flex: 0 0 auto;
  margin-top: 2px;
  border: 2px solid rgba(121, 226, 211, 0.2);
  border-top-color: var(--accent);
  border-radius: 50%;
  animation: spin 0.88s linear infinite;
}

.query-loading strong {
  display: block;
  color: var(--text-1);
  font-size: 12px;
  font-weight: 600;
  line-height: 1.5;
}

.query-loading p {
  margin-top: 1px;
  color: var(--text-3);
  font-size: 10.5px;
  line-height: 1.55;
}

.query-error {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 10px 11px;
  border: 1px solid rgba(255, 145, 140, 0.25);
  border-radius: 11px;
  background: rgba(92, 36, 39, 0.19);
  color: #ffd0cd;
}

.query-error > :deep(.ui-icon) {
  flex: 0 0 auto;
  margin-top: 2px;
  color: #ffaaa4;
}

.query-error-copy {
  min-width: 0;
  flex: 1;
}

.query-error-copy strong {
  display: block;
  color: #ffd9d5;
  font-size: 12px;
  font-weight: 600;
  line-height: 1.5;
}

.query-error-copy p {
  margin-top: 2px;
  color: #efbdb9;
  font-size: 11px;
  line-height: 1.6;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}

.retry-button {
  flex: 0 0 auto;
  padding: 5px 8px;
  border: 1px solid rgba(255, 170, 164, 0.27);
  border-radius: 7px;
  background: rgba(255, 145, 140, 0.08);
  color: #ffd9d5;
  font-size: 10.5px;
  line-height: 1.4;
  transition:
    border-color 0.16s ease,
    background 0.16s ease;
}

.retry-button:hover {
  border-color: rgba(255, 193, 187, 0.5);
  background: rgba(255, 145, 140, 0.14);
}

.answer-card {
  padding: 11px 12px;
  border: 1px solid rgba(102, 199, 189, 0.22);
  border-radius: 12px;
  background:
    linear-gradient(155deg, rgba(21, 57, 72, 0.52), rgba(8, 25, 40, 0.58)),
    rgba(8, 24, 38, 0.54);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.025);
}

.answer-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 7px;
}

.answer-title {
  display: inline-flex;
  flex: 0 0 auto;
  align-items: center;
  gap: 6px;
  color: var(--text-1);
  font-size: 12px;
  font-weight: 600;
  line-height: 1.4;
}

.answer-title :deep(.ui-icon) {
  color: var(--accent);
}

.mode-chip {
  display: inline-block;
  min-width: 0;
  max-width: 160px;
  padding: 3px 8px;
  overflow: hidden;
  border: 1px solid rgba(107, 188, 194, 0.2);
  border-radius: 999px;
  background: rgba(8, 32, 44, 0.52);
  color: #b3dad7;
  font-size: 9.5px;
  line-height: 1.4;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.answer-text {
  color: #d5e5eb;
  font-size: 12px;
  line-height: 1.78;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}

.result-files {
  display: flex;
  flex-direction: column;
  gap: 5px;
  margin-top: 10px;
  padding-top: 9px;
  border-top: 1px solid rgba(124, 177, 195, 0.12);
}

.files-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 1px;
  color: var(--text-3);
  font-size: 10px;
  line-height: 1.4;
}

.file-link {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: 8px;
  padding: 7px 8px;
  border: 1px solid rgba(115, 186, 201, 0.17);
  border-radius: 9px;
  background: rgba(7, 25, 39, 0.58);
  transition:
    border-color 0.16s ease,
    background 0.16s ease;
}

.file-link:hover {
  border-color: rgba(62, 224, 197, 0.42);
  background: rgba(30, 77, 84, 0.42);
}

.file-kind {
  display: inline-grid;
  min-width: 38px;
  height: 23px;
  flex: 0 0 auto;
  place-items: center;
  padding: 0 5px;
  border-radius: 6px;
  background: rgba(62, 224, 197, 0.1);
  color: #8af5e3;
  font-size: 8.5px;
  font-weight: 700;
  letter-spacing: 0.02em;
  line-height: 1;
}

.file-name {
  min-width: 0;
  flex: 1;
  overflow: hidden;
  color: var(--text-2);
  font-size: 11px;
  line-height: 1.5;
  overflow-wrap: anywhere;
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
}

.file-link > :deep(.ui-icon) {
  flex: 0 0 auto;
  color: var(--text-3);
}

.file-link:hover > :deep(.ui-icon) {
  color: var(--accent);
}

.no-file-note {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 9px;
  padding-top: 8px;
  border-top: 1px solid rgba(124, 177, 195, 0.1);
  color: var(--text-3);
  font-size: 10px;
  line-height: 1.5;
}

.no-file-note :deep(.ui-icon) {
  flex: 0 0 auto;
}

.delivery-section {
  margin-top: 13px;
}

.delivery-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 6px;
}

.delivery-title {
  display: flex;
  min-width: 0;
  align-items: baseline;
  gap: 6px;
}

.delivery-title strong {
  color: var(--text-1);
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 0.02em;
  white-space: nowrap;
}

.delivery-title span {
  color: var(--text-3);
  font-size: 10px;
  line-height: 1.4;
  white-space: nowrap;
}

.file-policy {
  display: flex;
  align-items: flex-start;
  gap: 5px;
  margin-bottom: 7px;
  color: var(--text-3);
  font-size: 10px;
  line-height: 1.5;
}

.file-policy :deep(.ui-icon) {
  flex: 0 0 auto;
  margin-top: 1px;
  opacity: 0.8;
}

.template-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.template-button {
  display: flex;
  width: 100%;
  min-width: 0;
  align-items: center;
  gap: 9px;
  padding: 6px 9px;
  border: 1px solid rgba(122, 175, 195, 0.14);
  border-radius: 9px;
  background: rgba(9, 28, 45, 0.46);
  text-align: left;
  transition:
    border-color 0.16s ease,
    background 0.16s ease;
}

.template-button:hover:not(:disabled) {
  border-color: rgba(62, 224, 197, 0.34);
  background: rgba(25, 64, 78, 0.4);
}

.template-button:disabled {
  opacity: 0.45;
}

.template-code {
  display: inline-grid;
  width: 34px;
  height: 26px;
  flex: 0 0 auto;
  place-items: center;
  border: 1px solid rgba(109, 188, 197, 0.2);
  border-radius: 6px;
  background: rgba(64, 139, 150, 0.11);
  color: #9de2dd;
  font-size: 9.5px;
  font-weight: 600;
  letter-spacing: 0.02em;
  line-height: 1;
}

.template-copy {
  display: flex;
  min-width: 0;
  flex: 1;
  flex-direction: column;
  gap: 1px;
}

.template-copy strong {
  overflow: hidden;
  color: var(--text-2);
  font-size: 11px;
  font-weight: 500;
  line-height: 1.35;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.template-copy small {
  overflow: hidden;
  color: var(--text-3);
  font-size: 9.5px;
  line-height: 1.35;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.template-button > :deep(.ui-icon) {
  flex: 0 0 auto;
  color: var(--text-3);
  transition:
    color 0.16s ease,
    transform 0.16s ease;
}

.template-button:hover:not(:disabled) > :deep(.ui-icon) {
  color: var(--accent);
  transform: translateX(2px);
}

.report-actions {
  display: grid;
  grid-template-columns: 1.08fr 1fr;
  gap: 6px;
  margin-top: 7px;
}

.report-button {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: 7px;
  padding: 8px;
  border: 1px solid rgba(122, 175, 195, 0.15);
  border-radius: 9px;
  background: rgba(9, 28, 45, 0.46);
  text-align: left;
  transition:
    border-color 0.16s ease,
    background 0.16s ease;
}

.report-button.is-primary {
  border-color: rgba(62, 224, 197, 0.27);
  background: linear-gradient(135deg, rgba(44, 115, 117, 0.35), rgba(15, 55, 68, 0.48));
  color: var(--accent-strong);
}

.report-button > :deep(.ui-icon) {
  flex: 0 0 auto;
  color: #9adfd8;
}

.report-button > span {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: 1px;
}

.report-button strong {
  overflow: hidden;
  color: var(--text-1);
  font-size: 11px;
  font-weight: 500;
  line-height: 1.35;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.report-button small {
  overflow: hidden;
  color: var(--text-3);
  font-size: 9.5px;
  line-height: 1.35;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.report-button:hover:not(:disabled) {
  border-color: rgba(62, 224, 197, 0.4);
  background: rgba(27, 69, 83, 0.44);
}

.report-button:disabled {
  opacity: 0.45;
}

.delivery-note {
  margin-top: 6px;
  color: var(--text-3);
  font-size: 9.5px;
  line-height: 1.55;
}

.qa-section.is-placeholder {
  opacity: 0.75;
}

.placeholder-note {
  min-height: 92px;
  padding: 14px 12px;
  border: 1px dashed rgba(124, 178, 198, 0.17);
  border-radius: 11px;
  color: var(--text-3);
  font-size: 11px;
  line-height: 1.75;
}

@media (max-width: 1280px) {
  .brand-copy p {
    display: none;
  }

  .topbar {
    padding: 0 14px;
  }

  .workspace {
    grid-template-columns: minmax(0, 1fr) 352px;
    gap: 10px;
    padding: 10px 12px 12px;
  }

  .header-badges {
    margin-left: 4px;
  }

  .top-controls {
    gap: 8px;
  }

  .control-group {
    gap: 4px;
  }

  .segmented button {
    padding: 0 9px;
  }
}

@media (max-width: 1120px) {
  .group-label {
    display: none;
  }

  .workspace {
    grid-template-columns: minmax(0, 1fr) 332px;
  }

  .brand-copy h1 {
    font-size: 17px;
  }

  .header-badges {
    margin-left: 0;
  }

  .epoch-badge > span {
    display: none;
  }

  .segmented button {
    padding: 0 8px;
    font-size: 11.5px;
  }

  .fullscreen-button span {
    display: none;
  }

  .fullscreen-button {
    width: 36px;
    padding: 0;
    justify-content: center;
  }
}

@media (max-height: 830px) and (min-width: 901px) {
  .topbar {
    height: 60px;
    flex-basis: 60px;
  }

  .workspace {
    padding-top: 9px;
    padding-bottom: 11px;
  }

  .side-panel {
    padding: 12px;
  }

  .panel-eyebrow-row {
    margin-bottom: 6px;
  }

  .object-card {
    padding: 10px 11px 9px;
  }

  .object-icon {
    width: 32px;
    height: 32px;
  }

  .object-title h2 {
    font-size: 16px;
  }

  .object-metrics {
    gap: 6px;
    margin-top: 8px;
  }

  .metric {
    padding: 5px 7px;
  }

  .metric dd {
    font-size: 14px;
  }

  .coordinate-row {
    margin-top: 7px;
    padding-top: 6px;
  }

  .qa-section {
    margin-top: 10px;
    padding-top: 10px;
  }

  .qa-heading {
    margin-bottom: 7px;
  }

  .query-scope {
    margin-bottom: 7px;
  }

  .quick-question {
    min-height: 42px;
    padding: 4px 7px;
  }

  .ask-form {
    margin-top: 7px;
  }

  .ask-input-wrap {
    height: 37px;
  }

  .delivery-section {
    margin-top: 10px;
  }

  .template-list {
    gap: 5px;
  }

  .template-button {
    padding: 4px 9px;
  }

  .template-copy small {
    display: none;
  }

  .template-code {
    height: 24px;
  }

  .report-actions {
    margin-top: 5px;
  }

  .report-button {
    padding: 6px 8px;
  }

  .delivery-note {
    display: none;
  }
}

@media (max-width: 900px) {
  :global(body) {
    overflow: auto;
  }

  .app-shell {
    height: auto;
    min-height: 100dvh;
    overflow: visible;
  }

  .topbar {
    height: auto;
    min-height: 60px;
    flex: 0 0 auto;
    flex-wrap: wrap;
    gap: 8px 12px;
    padding: 10px 12px;
  }

  .brand {
    flex: 1 1 360px;
    flex-wrap: wrap;
    gap: 8px 10px;
  }

  .brand-mark {
    width: 35px;
    height: 35px;
    border-radius: 10px;
  }

  .brand-copy h1 {
    font-size: 17px;
  }

  .header-badges {
    flex-basis: 100%;
    order: 3;
    margin-left: 45px;
  }

  .top-controls {
    flex: 1 1 auto;
    flex-wrap: wrap;
    justify-content: flex-end;
    gap: 6px;
  }

  .workspace {
    display: flex;
    flex: 0 0 auto;
    flex-direction: column;
    gap: 10px;
    padding: 10px 12px 18px;
  }

  .visual-column {
    flex: 0 0 auto;
    min-height: 0;
  }

  .stage-card {
    flex: 0 0 auto;
    height: clamp(360px, 56vh, 590px);
  }

  .side-panel {
    flex: 0 0 auto;
    overflow: visible;
    padding: 13px;
  }

  .qa-section {
    padding-bottom: 3px;
  }

  .delivery-note {
    display: none;
  }
}

@media (max-width: 560px) {
  .brand {
    flex-basis: 100%;
  }

  .header-badges {
    margin-left: 0;
  }

  .top-controls {
    justify-content: flex-start;
  }

  .segmented button {
    padding: 0 8px;
  }

  .quick-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .quick-question {
    min-height: 43px;
    flex-direction: row;
    align-items: center;
    justify-content: flex-start;
    gap: 8px;
  }

  .quick-code {
    font-size: 9.5px;
  }

  .quick-label {
    font-size: 12px;
  }

  .report-actions {
    grid-template-columns: 1fr;
  }

  .stage-caption {
    max-width: calc(100% - 24px);
  }

  .caption-detail {
    display: none;
  }

  .stage-hint {
    max-width: calc(100% - 32px);
  }
}
</style>
