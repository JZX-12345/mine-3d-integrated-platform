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
      columns: 2,
      metrics: [
        { label: '净宽', value: formatNumber(section.width, 2), unit: '米', tone: 'accent' },
        { label: '净高', value: formatNumber(section.height, 2), unit: '米', tone: 'accent' },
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
            <span>期次</span>
            <strong>{{ scene.epoch || '未注明' }}</strong>
          </span>
        </div>
      </div>

      <div class="top-controls">
        <div class="control-group">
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
          <section class="selection-panel" aria-label="选中对象信息" aria-live="polite">
            <div v-if="selectionInfo" class="object-card">
              <div class="object-title">
                <span class="object-eyebrow">{{ selectionInfo.eyebrow }}</span>
                <h2>{{ selectionInfo.title }}</h2>
                <p>{{ selectionInfo.subtitle }}</p>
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
              <strong>尚未选中对象</strong>
              <p>在三维场景或二维平面图中，点击拱门、巷道、断面或测温点查看属性。</p>
            </div>

            <div v-if="targets.length > 1" class="target-strip" aria-label="本次查询定位对象">
              <div class="target-caption">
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
              <strong>智能问答</strong>
            </div>

            <div class="query-scope">
              <label for="route-scope" class="scope-label">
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
                  <span class="answer-title">{{ answerTitle() }}</span>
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
                  <span>{{ lastActionKind === 'query' ? '本次仅作答，未生成文件' : '本次结果未附带文件，请查看上方说明' }}</span>
                </div>
              </article>
            </div>

            <section class="delivery-section" aria-label="按需制图与报告">
              <div class="delivery-heading">
                <strong>按需制图与报告</strong>
                <span>不覆盖历史文件</span>
              </div>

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
            </section>
          </section>
        </template>

        <template v-else>
          <section class="selection-panel" aria-label="选中对象信息">
            <div class="selection-empty" :class="{ 'is-error': Boolean(sceneError) }">
              <strong>{{ sceneError ? '对象信息暂不可用' : '正在准备场景数据' }}</strong>
              <p>{{ sceneError ? '请先重新加载场景，随后可选择对象查看属性。' : '场景载入后，可在这里查看选中对象的详细信息。' }}</p>
            </div>
          </section>
          <section class="qa-section is-placeholder" aria-label="智能问答">
            <div class="qa-heading">
              <strong>智能问答</strong>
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
  height: 56px;
  flex: 0 0 56px;
  align-items: center;
  justify-content: space-between;
  gap: 20px;
  padding: 0 20px;
  border-bottom: 1px solid var(--line);
  background: var(--bg-0);
}

.brand {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: 10px;
}

.brand-mark {
  display: grid;
  width: 28px;
  height: 28px;
  flex: 0 0 auto;
  place-items: center;
  color: var(--text-2);
}

.brand-copy {
  min-width: 0;
}

.brand-copy h1 {
  color: var(--text-1);
  font-size: var(--font-lg);
  font-weight: 600;
  letter-spacing: 0;
  line-height: 1.25;
  white-space: nowrap;
}

.header-badges {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: 14px;
  margin-left: 10px;
}

.demo-badge {
  display: inline-flex;
  flex: 0 0 auto;
  align-items: center;
  gap: 6px;
  color: var(--amber);
  font-size: var(--font-xs);
  line-height: 1.4;
  white-space: nowrap;
}

.demo-badge i {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
}

.demo-badge.is-live {
  color: var(--accent);
}

.demo-badge.is-loading {
  color: var(--text-3);
}

.epoch-badge {
  display: inline-flex;
  flex: 0 0 auto;
  align-items: baseline;
  gap: 5px;
  color: var(--text-3);
  font-size: var(--font-xs);
  line-height: 1.4;
  white-space: nowrap;
}

.epoch-badge strong {
  color: var(--text-2);
  font-size: var(--font-xs);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
}

.top-controls {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  gap: 8px;
}

.control-group {
  display: flex;
  align-items: center;
}

.segmented {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 3px;
  border: 1px solid var(--line);
  border-radius: var(--radius-md);
  background: var(--surface);
}

.segmented button {
  display: inline-flex;
  height: 30px;
  align-items: center;
  justify-content: center;
  gap: 6px;
  padding: 0 11px;
  border-radius: var(--radius-sm);
  color: var(--text-3);
  font-size: var(--font-sm);
  line-height: 1;
  white-space: nowrap;
  transition:
    color 0.16s ease,
    background 0.16s ease;
}

.segmented button:hover:not(:disabled) {
  background: var(--surface-soft);
  color: var(--text-1);
}

.segmented button.is-active {
  background: var(--surface-raised);
  color: var(--text-1);
}

.segmented button:disabled {
  opacity: 0.4;
}

.fullscreen-button {
  display: inline-flex;
  height: 36px;
  align-items: center;
  gap: 6px;
  padding: 0 11px;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  color: var(--text-2);
  font-size: var(--font-sm);
  line-height: 1;
  white-space: nowrap;
  transition:
    color 0.16s ease,
    border-color 0.16s ease;
}

.fullscreen-button:hover {
  border-color: var(--line-strong);
  color: var(--text-1);
}

.workspace {
  display: grid;
  min-height: 0;
  flex: 1 1 auto;
  grid-template-columns: minmax(0, 1fr) 372px;
  gap: 12px;
  padding: 12px 20px 16px;
}

.visual-column {
  display: flex;
  min-width: 0;
  min-height: 0;
  flex-direction: column;
  gap: 12px;
}

.stage-card {
  position: relative;
  min-height: 0;
  flex: 1 1 auto;
  overflow: hidden;
  border: 1px solid var(--line);
  border-radius: var(--radius-lg);
  background: #0b0d0f;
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
  font-size: var(--font-md);
  font-weight: 600;
}

.stage-state p {
  max-width: 430px;
  color: var(--text-3);
  font-size: var(--font-sm);
  line-height: 1.65;
}

.state-spinner {
  width: 24px;
  height: 24px;
  margin-bottom: 3px;
  border: 2px solid var(--line-strong);
  border-top-color: var(--accent);
  border-radius: 50%;
  animation: spin 0.9s linear infinite;
}

.state-icon {
  display: grid;
  width: 44px;
  height: 44px;
  margin-bottom: 3px;
  place-items: center;
  color: var(--amber);
  border: 1px solid rgba(255, 189, 105, 0.24);
  border-radius: var(--radius-sm);
  background: var(--amber-soft);
}

.stage-state.is-error p {
  max-width: 480px;
  color: var(--text-2);
  overflow-wrap: anywhere;
}

.state-retry {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin-top: 8px;
  padding: 8px 14px;
  border: 1px solid var(--line-strong);
  border-radius: var(--radius-sm);
  color: var(--text-1);
  font-size: var(--font-sm);
  transition:
    border-color 0.16s ease,
    background 0.16s ease;
}

.state-retry:hover {
  border-color: var(--accent-line);
  background: var(--surface-soft);
}

.side-panel {
  min-height: 0;
  overflow-x: hidden;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: 16px;
  border: 1px solid var(--line);
  border-radius: var(--radius-lg);
  background: var(--surface);
}

.object-card {
  position: relative;
}

.object-title {
  min-width: 0;
}

.object-eyebrow {
  display: block;
  margin-bottom: 3px;
  color: var(--text-3);
  font-size: var(--font-xs);
  font-weight: 500;
  letter-spacing: 0.02em;
  line-height: 1.4;
}

.object-title h2 {
  overflow: hidden;
  color: var(--text-1);
  font-size: var(--font-lg);
  font-weight: 600;
  letter-spacing: 0;
  line-height: 1.25;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.object-title p {
  margin-top: 4px;
  overflow: hidden;
  color: var(--text-3);
  font-size: var(--font-sm);
  line-height: 1.5;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.object-metrics {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  row-gap: 10px;
  margin-top: 12px;
}

.object-metrics.cols-3 {
  grid-template-columns: repeat(3, minmax(0, 1fr));
}

.metric {
  min-width: 0;
}

.object-metrics.cols-2 .metric:nth-child(even) {
  padding-left: 12px;
  border-left: 1px solid var(--line);
}

.object-metrics.cols-3 .metric + .metric {
  padding-left: 12px;
  border-left: 1px solid var(--line);
}

.metric dt {
  margin-bottom: 4px;
  overflow: hidden;
  color: var(--text-3);
  font-size: var(--font-xs);
  line-height: 1.4;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.metric dd {
  display: flex;
  min-width: 0;
  align-items: baseline;
  gap: 4px;
  color: var(--text-1);
  font-size: var(--font-lg);
  font-variant-numeric: tabular-nums;
  line-height: 1.3;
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
  font-size: var(--font-xs);
  font-weight: 400;
}

.metric.is-accent dd {
  color: var(--accent-strong);
}

.metric.is-warn dd {
  color: var(--amber);
}

.metric.is-text dd {
  font-size: var(--font-sm);
  font-weight: 500;
  line-height: 1.5;
  white-space: normal;
}

.metric.is-text dd strong {
  font-weight: 500;
  overflow-wrap: anywhere;
}

.coordinate-row {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  margin-top: 10px;
  padding-top: 8px;
  border-top: 1px solid var(--line);
}

.coordinate-label {
  flex: 0 0 auto;
  color: var(--text-3);
  font-size: var(--font-xs);
  line-height: 1.6;
  white-space: nowrap;
}

.coordinate-values {
  display: flex;
  min-width: 0;
  flex: 1;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 2px 10px;
  color: var(--text-2);
  font-size: var(--font-xs);
  font-variant-numeric: tabular-nums;
  line-height: 1.6;
  white-space: nowrap;
}

.coordinate-values b {
  margin-right: 3px;
  color: var(--text-3);
  font-weight: 500;
}

.selection-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 5px;
  padding: 28px 8px;
  color: var(--text-2);
  text-align: center;
}

.selection-empty strong {
  color: var(--text-2);
  font-size: var(--font-sm);
  font-weight: 600;
}

.selection-empty.is-error strong {
  color: var(--amber);
}

.selection-empty p {
  max-width: 280px;
  color: var(--text-3);
  font-size: var(--font-xs);
  line-height: 1.65;
}

.target-strip {
  margin-top: 16px;
  padding-top: 12px;
  border-top: 1px solid var(--line);
}

.target-caption {
  display: flex;
  align-items: center;
  gap: 5px;
  margin-bottom: 8px;
  color: var(--text-3);
  font-size: var(--font-xs);
  line-height: 1.4;
}

.target-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.target-chip {
  max-width: 100%;
  padding: 4px 8px;
  overflow: hidden;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  color: var(--text-2);
  font-size: var(--font-xs);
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
  border-color: var(--accent-line);
  background: var(--accent-soft);
  color: var(--text-1);
}

.qa-section {
  margin-top: 14px;
  padding-top: 14px;
  border-top: 1px solid var(--line);
}

.qa-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 8px;
}

.qa-heading strong {
  color: var(--text-1);
  font-size: var(--font-md);
  font-weight: 600;
  letter-spacing: 0;
  line-height: 1.4;
}

.query-scope {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: 10px;
  margin-bottom: 8px;
}

.scope-label {
  display: inline-flex;
  flex: 0 0 auto;
  align-items: center;
  color: var(--text-3);
  font-size: var(--font-xs);
  line-height: 1.3;
  white-space: nowrap;
}

.scope-controls {
  display: flex;
  min-width: 0;
  flex: 1;
  align-items: center;
  gap: 10px;
}

.select-wrap {
  position: relative;
  display: block;
  width: 122px;
  flex: 0 0 auto;
}

.select-wrap select {
  display: block;
  width: 100%;
  height: 36px;
  padding: 0 28px 0 10px;
  overflow: hidden;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  outline: none;
  appearance: none;
  background: var(--bg-1);
  color: var(--text-1);
  font-size: var(--font-sm);
  line-height: 1.3;
  text-overflow: ellipsis;
  white-space: nowrap;
  cursor: pointer;
  transition: border-color 0.16s ease;
}

.select-wrap select:hover:not(:disabled) {
  border-color: var(--line-strong);
}

.select-wrap select:focus-visible {
  border-color: var(--accent-line);
  outline: 2px solid var(--accent-soft);
  outline-offset: 1px;
}

.select-wrap select:disabled {
  cursor: not-allowed;
  opacity: 0.55;
}

.select-wrap select option {
  background: var(--surface-raised);
  color: var(--text-1);
}

.select-chevron {
  position: absolute;
  top: 50%;
  right: 8px;
  color: var(--text-3);
  pointer-events: none;
  transform: translateY(-50%);
}

.context-chip {
  display: inline-flex;
  min-width: 0;
  flex: 1 1 auto;
  align-items: center;
  overflow: hidden;
  color: var(--text-3);
  font-size: var(--font-xs);
  line-height: 1.4;
  white-space: nowrap;
}

.context-chip > span {
  overflow: hidden;
  text-overflow: ellipsis;
}

.context-chip.is-warning {
  color: var(--amber);
}

.quick-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 2px 6px;
}

.quick-question {
  display: flex;
  min-width: 0;
  min-height: 34px;
  align-items: baseline;
  justify-content: flex-start;
  gap: 7px;
  padding: 6px 8px;
  overflow: hidden;
  border: 0;
  border-radius: var(--radius-sm);
  background: transparent;
  text-align: left;
  transition: background 0.16s ease;
}

.quick-question:hover:not(:disabled) {
  background: var(--surface-soft);
}

.quick-question:disabled {
  opacity: 0.46;
}

.quick-question.is-active {
  background: var(--surface-raised);
}

.quick-code {
  flex: 0 0 auto;
  color: var(--text-3);
  font-size: var(--font-xs);
  font-variant-numeric: tabular-nums;
  line-height: 1.5;
}

.quick-question.is-active .quick-code {
  color: var(--accent);
}

.quick-label {
  max-width: 100%;
  overflow: hidden;
  color: var(--text-2);
  font-size: var(--font-sm);
  font-weight: 500;
  line-height: 1.5;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.quick-question:hover .quick-label,
.quick-question.is-active .quick-label {
  color: var(--text-1);
}

.ask-form {
  margin-top: 8px;
}

.ask-input-wrap {
  display: flex;
  height: 40px;
  align-items: center;
  gap: 8px;
  padding: 0 4px 0 12px;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  background: var(--bg-1);
  transition: border-color 0.16s ease;
}

.ask-input-wrap:focus-within {
  border-color: var(--accent-line);
}

.ask-input-wrap.has-error {
  border-color: rgba(255, 145, 140, 0.55);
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
  font-size: var(--font-sm);
  line-height: 1.4;
}

.ask-input-wrap input:disabled {
  cursor: not-allowed;
  opacity: 0.58;
}

.send-button {
  display: grid;
  width: 32px;
  height: 32px;
  flex: 0 0 auto;
  place-items: center;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  background: var(--accent);
  color: var(--accent-ink);
  transition:
    background 0.16s ease,
    border-color 0.16s ease,
    color 0.16s ease;
}

.send-button:hover:not(:disabled) {
  background: var(--accent-strong);
}

.send-button:disabled {
  border-color: var(--line);
  background: var(--surface-raised);
  color: var(--text-3);
  opacity: 0.75;
}

.input-error {
  margin-top: 6px;
  color: var(--danger);
  font-size: var(--font-xs);
  line-height: 1.5;
}

.model-data-note {
  margin-top: 6px;
  color: var(--text-3);
  font-size: var(--font-xs);
  line-height: 1.6;
}

.response-dock {
  scroll-margin: 10px;
}

.response-dock:not(:empty) {
  margin-top: 12px;
}

.query-loading {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 12px;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  background: var(--surface-soft);
}

.spinner {
  width: 16px;
  height: 16px;
  flex: 0 0 auto;
  margin-top: 2px;
  border: 2px solid var(--line-strong);
  border-top-color: var(--accent);
  border-radius: 50%;
  animation: spin 0.88s linear infinite;
}

.query-loading strong {
  display: block;
  color: var(--text-1);
  font-size: var(--font-sm);
  font-weight: 600;
  line-height: 1.5;
}

.query-loading p {
  margin-top: 1px;
  color: var(--text-3);
  font-size: var(--font-xs);
  line-height: 1.55;
}

.query-error {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 12px;
  border: 1px solid rgba(255, 145, 140, 0.3);
  border-radius: var(--radius-sm);
  background: var(--danger-soft);
  color: var(--text-2);
}

.query-error > :deep(.ui-icon) {
  flex: 0 0 auto;
  margin-top: 2px;
  color: var(--danger);
}

.query-error-copy {
  min-width: 0;
  flex: 1;
}

.query-error-copy strong {
  display: block;
  color: var(--text-1);
  font-size: var(--font-sm);
  font-weight: 600;
  line-height: 1.5;
}

.query-error-copy p {
  margin-top: 2px;
  color: var(--text-2);
  font-size: var(--font-xs);
  line-height: 1.6;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}

.retry-button {
  flex: 0 0 auto;
  padding: 5px 9px;
  border: 1px solid rgba(255, 145, 140, 0.32);
  border-radius: var(--radius-sm);
  color: var(--text-1);
  font-size: var(--font-xs);
  line-height: 1.4;
  transition:
    border-color 0.16s ease,
    background 0.16s ease;
}

.retry-button:hover {
  border-color: rgba(255, 170, 164, 0.55);
  background: rgba(255, 145, 140, 0.1);
}

.answer-card {
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  background: var(--surface-soft);
}

.answer-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 8px;
}

.answer-title {
  flex: 0 0 auto;
  color: var(--text-1);
  font-size: var(--font-sm);
  font-weight: 600;
  line-height: 1.4;
}

.mode-chip {
  display: inline-block;
  min-width: 0;
  max-width: 160px;
  overflow: hidden;
  color: var(--text-3);
  font-size: var(--font-xs);
  line-height: 1.4;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.answer-text {
  color: var(--text-2);
  font-size: var(--font-sm);
  line-height: 1.75;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}

.result-files {
  display: flex;
  flex-direction: column;
  gap: 0;
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px solid var(--line);
}

.files-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 4px;
  color: var(--text-3);
  font-size: var(--font-xs);
  line-height: 1.4;
}

.file-link {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: 8px;
  padding: 8px 0;
  border-top: 1px solid var(--line);
}

.file-kind {
  flex: 0 0 auto;
  min-width: 34px;
  color: var(--text-3);
  font-size: var(--font-xs);
  font-weight: 600;
  line-height: 1.5;
}

.file-name {
  display: -webkit-box;
  min-width: 0;
  flex: 1;
  overflow: hidden;
  color: var(--text-2);
  font-size: var(--font-xs);
  line-height: 1.5;
  overflow-wrap: anywhere;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
}

.file-link:hover .file-name {
  color: var(--text-1);
}

.file-link > :deep(.ui-icon) {
  flex: 0 0 auto;
  color: var(--text-3);
}

.file-link:hover > :deep(.ui-icon) {
  color: var(--accent);
}

.no-file-note {
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px solid var(--line);
  color: var(--text-3);
  font-size: var(--font-xs);
  line-height: 1.5;
}

.delivery-section {
  margin-top: 14px;
  padding-top: 14px;
  border-top: 1px solid var(--line);
}

.delivery-heading {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 4px;
}

.delivery-heading strong {
  color: var(--text-1);
  font-size: var(--font-md);
  font-weight: 600;
  letter-spacing: 0;
  line-height: 1.4;
}

.delivery-heading span {
  color: var(--text-3);
  font-size: var(--font-xs);
  line-height: 1.4;
  white-space: nowrap;
}

.template-list {
  display: flex;
  flex-direction: column;
}

.template-button {
  display: flex;
  width: 100%;
  min-width: 0;
  align-items: center;
  gap: 10px;
  padding: 8px 4px;
  border-top: 1px solid var(--line);
  border-radius: 0;
  background: transparent;
  text-align: left;
  transition: background 0.16s ease;
}

.template-button:last-child {
  border-bottom: 1px solid var(--line);
}

.template-button:hover:not(:disabled) {
  background: var(--surface-soft);
}

.template-button:disabled {
  opacity: 0.45;
}

.template-code {
  flex: 0 0 auto;
  width: 32px;
  color: var(--text-3);
  font-size: var(--font-xs);
  font-weight: 600;
  letter-spacing: 0.02em;
  line-height: 1.4;
}

.template-copy {
  display: flex;
  min-width: 0;
  flex: 1;
  flex-direction: column;
  gap: 2px;
}

.template-copy strong {
  overflow: hidden;
  color: var(--text-1);
  font-size: var(--font-sm);
  font-weight: 500;
  line-height: 1.4;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.template-copy small {
  overflow: hidden;
  color: var(--text-3);
  font-size: var(--font-xs);
  line-height: 1.4;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.template-button > :deep(.ui-icon) {
  flex: 0 0 auto;
  color: var(--text-3);
  transition: color 0.16s ease;
}

.template-button:hover:not(:disabled) > :deep(.ui-icon) {
  color: var(--text-1);
}

.report-actions {
  display: grid;
  grid-template-columns: 1.08fr 1fr;
  gap: 8px;
  margin-top: 10px;
}

.report-button {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  background: transparent;
  text-align: left;
  transition:
    border-color 0.16s ease,
    background 0.16s ease;
}

.report-button.is-primary {
  border-color: var(--text-1);
  background: var(--text-1);
  color: var(--bg-0);
}

.report-button > :deep(.ui-icon) {
  flex: 0 0 auto;
  color: var(--text-3);
}

.report-button.is-primary > :deep(.ui-icon) {
  color: var(--bg-0);
}

.report-button > span {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: 2px;
}

.report-button strong {
  overflow: hidden;
  color: var(--text-1);
  font-size: var(--font-sm);
  font-weight: 500;
  line-height: 1.4;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.report-button small {
  overflow: hidden;
  color: var(--text-3);
  font-size: var(--font-xs);
  line-height: 1.4;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.report-button.is-primary strong,
.report-button.is-primary small {
  color: var(--bg-0);
}

.report-button.is-primary small {
  opacity: 0.68;
}

.report-button:hover:not(:disabled) {
  border-color: var(--line-strong);
  background: var(--surface-soft);
}

.report-button.is-primary:hover:not(:disabled) {
  border-color: #fff;
  background: #fff;
}

.report-button:disabled {
  opacity: 0.45;
}

.qa-section.is-placeholder {
  opacity: 0.75;
}

.placeholder-note {
  min-height: 78px;
  padding: 14px 0;
  color: var(--text-3);
  font-size: var(--font-sm);
  line-height: 1.7;
}

@media (max-width: 1280px) {
  .topbar {
    padding: 0 16px;
  }

  .workspace {
    grid-template-columns: minmax(0, 1fr) 352px;
    gap: 12px;
    padding: 12px 16px 16px;
  }

  .header-badges {
    margin-left: 4px;
  }

  .segmented button {
    padding: 0 9px;
  }
}

@media (max-width: 1120px) {
  .workspace {
    grid-template-columns: minmax(0, 1fr) 332px;
  }

  .epoch-badge > span {
    display: none;
  }

  .segmented button {
    padding: 0 8px;
  }

  .fullscreen-button {
    width: 36px;
    padding: 0;
    justify-content: center;
  }

  .fullscreen-button span {
    display: none;
  }
}

@media (max-height: 830px) and (min-width: 901px) {
  .topbar {
    height: 52px;
    flex-basis: 52px;
  }

  .workspace {
    padding-top: 8px;
    padding-bottom: 10px;
  }

  .side-panel {
    padding: 12px 16px;
  }

  .object-metrics {
    row-gap: 8px;
    margin-top: 10px;
  }

  .coordinate-row {
    margin-top: 8px;
    padding-top: 6px;
  }

  .qa-section {
    margin-top: 10px;
    padding-top: 10px;
  }

  .qa-heading {
    margin-bottom: 6px;
  }

  .query-scope {
    margin-bottom: 6px;
  }

  .quick-question {
    min-height: 30px;
    padding: 4px 8px;
  }

  .ask-form {
    margin-top: 6px;
  }

  .ask-input-wrap {
    height: 38px;
  }

  .template-button {
    padding: 6px 4px;
  }

  .template-copy small {
    display: none;
  }

  .delivery-section {
    margin-top: 10px;
    padding-top: 10px;
  }

  .report-actions {
    margin-top: 8px;
  }

  .report-button {
    padding: 6px 8px;
  }
}

</style>
