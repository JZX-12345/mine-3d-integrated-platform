<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { LineChart, ScatterChart } from 'echarts/charts'
import { GridComponent, MarkLineComponent, TooltipComponent } from 'echarts/components'
import * as echarts from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import type { EChartsOption } from 'echarts'
import {
  buildProfile,
  formatNumber,
  isFiniteNumber,
  isPoint3,
  niceStep,
  projectPointToRoute,
  type MineRoute,
  type MineSection,
  type SceneData,
} from '../utils/scene'
import UiIcon from './UiIcon.vue'

echarts.use([LineChart, ScatterChart, GridComponent, TooltipComponent, MarkLineComponent, CanvasRenderer])

type AxisTab = 'profile' | 'section'

interface TooltipItem {
  seriesName?: string
  value?: unknown
  data?: unknown
}

interface SectionChartDatum {
  name: string
  value: [number, number]
  sectionId: string
  s: number
  width: number
  height: number
  itemStyle: {
    color: string
    borderColor: string
    borderWidth: number
  }
  label: {
    color: string
    backgroundColor: string
    borderColor?: string
    borderWidth?: number
  }
}

const props = defineProps<{
  data: SceneData
  selectedId: string
  activeRoute: string
  targets: string[]
}>()

const emit = defineEmits<{
  (event: 'select', id: string): void
}>()

const collapsed = ref(false)
const activeTab = ref<AxisTab>('profile')
const chartHost = ref<HTMLDivElement | null>(null)

let chart: ReturnType<typeof echarts.init> | null = null
let resizeObserver: ResizeObserver | null = null
let frameRequest = 0

const activeRouteData = computed<MineRoute | null>(() => {
  return props.data.routes.find((route) => route.id === props.activeRoute) ?? props.data.routes[0] ?? null
})

const selectedSection = computed<MineSection | null>(() => {
  return props.data.sections.find((section) => section.id === props.selectedId) ?? null
})

const profile = computed(() => buildProfile(activeRouteData.value))
const routeSections = computed(() => {
  const routeId = activeRouteData.value?.id
  return routeId ? props.data.sections.filter((section) => section.route === routeId) : []
})
const quickSections = computed(() => props.data.sections.slice(0, 5))

const hasChart = computed(() => {
  if (activeTab.value === 'profile') return profile.value.length > 0
  return Boolean(selectedSection.value)
})

const chartAriaLabel = computed(() => {
  if (activeTab.value === 'profile') {
    const route = activeRouteData.value
    return route ? `${route.name}中线纵剖面图，横轴为水平里程，纵轴为高程` : '路线纵剖面图'
  }
  const section = selectedSection.value
  return section ? `${section.id}横断面示意图，净宽${formatNumber(section.width, 2)}米，净高${formatNumber(section.height, 2)}米` : '已测断面横断面示意图'
})

function chartXForSection(route: MineRoute | null, section: MineSection): number {
  if (!route) return section.s
  if (isPoint3(section.pos)) {
    const projected = projectPointToRoute(route, section.pos)
    if (projected) return projected.along
  }
  return section.s
}

function buildProfileOption(): EChartsOption {
  const route = activeRouteData.value
  const samples = profile.value
  const total = samples[samples.length - 1]?.distance ?? 0
  const zValues = samples.map((sample) => sample.z)
  if (selectedSection.value && selectedSection.value.route === route?.id) {
    zValues.push(selectedSection.value.pos[2])
  }
  const minZ = Math.min(...zValues)
  const maxZ = Math.max(...zValues)
  const pad = Math.max((maxZ - minZ) * 0.16, 0.8)
  const selected = selectedSection.value && selectedSection.value.route === route?.id ? selectedSection.value : null
  const selectedX = selected && route ? chartXForSection(route, selected) : null

  const sectionData: SectionChartDatum[] = routeSections.value
    .filter((section) => isFiniteNumber(section.s) && isPoint3(section.pos))
    .map((section) => {
      const isSelected = section.id === props.selectedId
      const isTarget = props.targets.includes(section.id)
      const x = chartXForSection(route, section)
      return {
        name: section.id,
        value: [x, section.pos[2]],
        sectionId: section.id,
        s: section.s,
        width: section.width,
        height: section.height,
        itemStyle: {
          color: isSelected ? '#68f3dc' : isTarget ? '#f3f4f5' : '#b4dce4',
          borderColor: isSelected ? '#effffb' : isTarget ? '#ffffff' : '#141719',
          borderWidth: 1.6,
        },
        label: {
          color: isSelected ? '#062c29' : isTarget ? '#f3f4f5' : '#c6cbd0',
          backgroundColor: isSelected ? '#67f1da' : isTarget ? 'rgba(15, 17, 19, 0.94)' : 'rgba(15, 17, 19, 0.9)',
          borderColor: isTarget ? 'rgba(255, 255, 255, 0.6)' : 'transparent',
          borderWidth: 1,
        },
      }
    })

  const axisStep = niceStep(Math.max(total, 1), 4)
  const axisMax = Math.max(axisStep, Math.ceil(total / axisStep) * axisStep)

  return {
    animation: !window.matchMedia('(prefers-reduced-motion: reduce)').matches,
    animationDuration: 360,
    animationDurationUpdate: 260,
    animationEasing: 'cubicOut',
    grid: { left: 62, right: 30, top: 25, bottom: 39, containLabel: false },
    tooltip: {
      trigger: 'axis',
      confine: true,
      renderMode: 'richText',
      backgroundColor: '#141719',
      borderColor: 'rgba(255, 255, 255, 0.14)',
      borderWidth: 1,
      padding: [9, 11],
      textStyle: { color: '#e6e9ec', fontSize: 12, lineHeight: 19 },
      extraCssText: 'border-radius:8px;box-shadow:none;',
      axisPointer: {
        type: 'line',
        snap: true,
        lineStyle: { color: 'rgba(255, 255, 255, 0.22)', width: 1, type: 'dashed' },
      },
      formatter: (raw: unknown) => {
        const items = (Array.isArray(raw) ? raw : [raw]) as TooltipItem[]
        const lines: string[] = [`${route?.name ?? '路线'} · 纵剖面`]
        for (const item of items) {
          if (item.seriesName === '巷道中线') {
            const value = Array.isArray(item.value) ? item.value : []
            lines.push(`中线高程    ${formatNumber(Number(value[1]), 2)} 米`)
          }
          if (item.seriesName === '已测断面') {
            const datum = item.data as SectionChartDatum | undefined
            if (datum?.sectionId) {
              lines.push(
                `${datum.sectionId}   里程 ${formatNumber(datum.s, 1)} 米 · 净宽 ${formatNumber(datum.width, 2)} 米 · 净高 ${formatNumber(datum.height, 2)} 米`,
              )
            }
          }
        }
        return lines.join('\n')
      },
    },
    xAxis: {
      type: 'value',
      min: 0,
      max: axisMax,
      splitNumber: 4,
      name: '水平里程（米）',
      nameLocation: 'middle',
      nameGap: 29,
      nameTextStyle: { color: '#858c94', fontSize: 12 },
      axisLine: { lineStyle: { color: 'rgba(255, 255, 255, 0.16)' } },
      axisTick: { show: false },
      axisLabel: { color: '#858c94', fontSize: 12, margin: 9 },
      splitLine: { show: true, lineStyle: { color: 'rgba(255, 255, 255, 0.07)', type: 'dashed' } },
    },
    yAxis: {
      type: 'value',
      min: minZ - pad,
      max: maxZ + pad,
      splitNumber: 3,
      name: '高程（米）',
      nameLocation: 'middle',
      nameGap: 42,
      nameRotate: 90,
      nameTextStyle: { color: '#858c94', fontSize: 12 },
      axisLine: { show: false },
      axisTick: { show: false },
      axisLabel: { color: '#858c94', fontSize: 12, margin: 9 },
      splitLine: { show: true, lineStyle: { color: 'rgba(255, 255, 255, 0.07)', type: 'dashed' } },
    },
    series: [
      {
        name: '巷道中线',
        type: 'line',
        data: samples.map((sample) => [sample.distance, sample.z] as [number, number]),
        showSymbol: false,
        symbol: 'circle',
        symbolSize: 5,
        smooth: false,
        lineStyle: { color: '#42dfc8', width: 2.2, cap: 'round', join: 'round' },
        itemStyle: { color: '#69f3dc', borderColor: '#082334', borderWidth: 1.5 },
        areaStyle: { color: 'rgba(62, 224, 197, 0.085)' },
        emphasis: { focus: 'series', lineStyle: { width: 2.8 } },
        z: 2,
        markLine: {
          silent: true,
          symbol: ['none', 'none'],
          animation: false,
          lineStyle: { color: 'rgba(103, 241, 218, 0.45)', width: 1, type: 'dashed' },
          label: { show: false },
          data: selectedX !== null ? [{ xAxis: selectedX }] : [],
        },
      },
      {
        name: '已测断面',
        type: 'scatter',
        data: sectionData,
        symbol: 'circle',
        symbolSize: 9,
        z: 5,
        cursor: 'pointer',
        itemStyle: { borderWidth: 1.6 },
        label: {
          show: true,
          position: 'top',
          distance: 6,
          formatter: '{b}',
          fontFamily: '"Microsoft YaHei UI", "Microsoft YaHei", sans-serif',
          fontSize: 12,
          fontWeight: 600,
          padding: [2, 4],
          borderRadius: 4,
        },
        emphasis: { scale: 1.3 },
      },
    ],
  }
}

function buildSectionContour(section: MineSection): { points: [number, number][]; width: number; height: number } {
  const width = isFiniteNumber(section.width) && section.width > 0 ? section.width : 0.1
  const height = isFiniteNumber(section.height) && section.height > 0 ? section.height : 0.1
  const rise = Math.min(height * 0.42, width * 0.5)
  const shoulder = height - rise
  const points: [number, number][] = []
  points.push([-width / 2, 0], [-width / 2, shoulder])
  const archSteps = 24
  for (let index = 1; index < archSteps; index += 1) {
    const angle = Math.PI - (Math.PI * index) / archSteps
    points.push([(width / 2) * Math.cos(angle), shoulder + rise * Math.sin(angle)])
  }
  points.push([width / 2, shoulder], [width / 2, 0], [-width / 2, 0])
  return { points, width, height }
}

function buildSectionOption(): EChartsOption {
  const section = selectedSection.value
  const contour = section ? buildSectionContour(section) : { points: [], width: 1, height: 1 }
  const hostWidth = chartHost.value?.clientWidth ?? 760
  const hostHeight = chartHost.value?.clientHeight ?? 160
  const availablePlotWidth = Math.max(180, hostWidth - 62 - 30)
  const plotWidth = Math.min(340, availablePlotWidth)
  const plotHeight = Math.max(58, hostHeight - 25 - 34)
  const unitsPerPx = Math.max((contour.width * 1.38) / plotWidth, (contour.height * 1.3) / plotHeight)
  const spanX = plotWidth * unitsPerPx
  const spanY = plotHeight * unitsPerPx
  const centerY = contour.height / 2
  const sideExtra = Math.max(0, (availablePlotWidth - plotWidth) / 2)

  return {
    animation: !window.matchMedia('(prefers-reduced-motion: reduce)').matches,
    animationDuration: 360,
    animationDurationUpdate: 260,
    animationEasing: 'cubicOut',
    grid: { left: 62 + sideExtra, right: 30 + sideExtra, top: 25, bottom: 34, containLabel: false },
    tooltip: {
      trigger: 'axis',
      confine: true,
      renderMode: 'richText',
      backgroundColor: '#141719',
      borderColor: 'rgba(255, 255, 255, 0.14)',
      borderWidth: 1,
      padding: [9, 11],
      textStyle: { color: '#e6e9ec', fontSize: 12, lineHeight: 19 },
      extraCssText: 'border-radius:8px;box-shadow:none;',
      axisPointer: {
        type: 'cross',
        lineStyle: { color: 'rgba(255, 255, 255, 0.22)', width: 1, type: 'dashed' },
        crossStyle: { color: 'rgba(255, 255, 255, 0.22)', width: 1 },
        label: { backgroundColor: '#2a2d30', color: '#e6e9ec', fontSize: 12 },
      },
      formatter: (raw: unknown) => {
        const items = (Array.isArray(raw) ? raw : [raw]) as TooltipItem[]
        const first = items[0]
        const value = first && Array.isArray(first.value) ? first.value : []
        return [
          `${section?.id ?? '断面'} · 轮廓坐标`,
          `横向偏移    ${formatNumber(Number(value[0]), 2)} 米`,
          `相对高程    ${formatNumber(Number(value[1]), 2)} 米`,
        ].join('\n')
      },
    },
    xAxis: {
      type: 'value',
      min: -spanX / 2,
      max: spanX / 2,
      splitNumber: 4,
      name: '横向偏移（米）',
      nameLocation: 'middle',
      nameGap: 27,
      nameTextStyle: { color: '#858c94', fontSize: 12 },
      axisLine: { lineStyle: { color: 'rgba(255, 255, 255, 0.16)' } },
      axisTick: { show: false },
      axisLabel: { color: '#858c94', fontSize: 12, margin: 8, formatter: (value: number) => Number(value).toFixed(1) },
      splitLine: { show: true, lineStyle: { color: 'rgba(255, 255, 255, 0.07)', type: 'dashed' } },
    },
    yAxis: {
      type: 'value',
      min: centerY - spanY / 2,
      max: centerY + spanY / 2,
      splitNumber: 3,
      name: '相对高程（米）',
      nameLocation: 'middle',
      nameGap: 42,
      nameRotate: 90,
      nameTextStyle: { color: '#858c94', fontSize: 12 },
      axisLine: { show: false },
      axisTick: { show: false },
      axisLabel: { color: '#858c94', fontSize: 12, margin: 9, formatter: (value: number) => Number(value).toFixed(1) },
      splitLine: { show: true, lineStyle: { color: 'rgba(255, 255, 255, 0.07)', type: 'dashed' } },
    },
    series: [
      {
        name: '横断面轮廓',
        type: 'line',
        data: contour.points,
        showSymbol: false,
        symbol: 'none',
        smooth: false,
        silent: true,
        lineStyle: { color: '#58ecd4', width: 2.4, cap: 'round', join: 'round' },
        areaStyle: { color: 'rgba(62, 224, 197, 0.105)' },
        emphasis: { disabled: true },
        z: 2,
      },
    ],
  }
}

function drawOption(instance: ReturnType<typeof echarts.init>) {
  if (collapsed.value) return
  if (!hasChart.value) {
    instance.clear()
    return
  }
  instance.setOption(activeTab.value === 'profile' ? buildProfileOption() : buildSectionOption(), {
    notMerge: true,
  })
}

function ensureChart(): ReturnType<typeof echarts.init> | null {
  if (!chartHost.value) return null
  if (!chart) {
    chart = echarts.init(chartHost.value, undefined, { renderer: 'canvas' })
    chart.on('click', (params) => {
      const data = params.data as { sectionId?: unknown } | undefined
      if (typeof data?.sectionId === 'string') {
        emit('select', data.sectionId)
      }
    })
  }
  return chart
}

function renderChart() {
  if (collapsed.value) return
  const instance = ensureChart()
  if (!instance) return
  instance.resize()
  drawOption(instance)
}

function scheduleResize() {
  cancelAnimationFrame(frameRequest)
  frameRequest = requestAnimationFrame(() => {
    if (collapsed.value) return
    const instance = ensureChart()
    if (!instance) return
    instance.resize()
    drawOption(instance)
  })
}

function selectQuickSection(id: string) {
  emit('select', id)
}

function toggleCollapsed() {
  collapsed.value = !collapsed.value
}

watch(
  () => [props.data, props.selectedId, props.activeRoute, props.targets.join('\u0001'), activeTab.value, collapsed.value] as const,
  async () => {
    await nextTick()
    renderChart()
  },
  { flush: 'post' },
)

onMounted(async () => {
  if (props.data.routes.length === 0 && props.data.sections.length > 0) {
    activeTab.value = 'section'
  }
  await nextTick()
  if (chartHost.value) {
    resizeObserver = new ResizeObserver(() => scheduleResize())
    resizeObserver.observe(chartHost.value)
  }
  renderChart()
})

onBeforeUnmount(() => {
  cancelAnimationFrame(frameRequest)
  resizeObserver?.disconnect()
  resizeObserver = null
  if (chart) {
    chart.dispose()
    chart = null
  }
})
</script>

<template>
  <section
    class="analysis-panel"
    :class="{ 'is-collapsed': collapsed, 'is-section': activeTab === 'section' }"
    aria-label="剖面分析面板"
  >
    <header class="panel-head">
      <div class="panel-heading">
        <strong>剖面分析</strong>
      </div>

      <div v-show="!collapsed" class="panel-tabs" role="tablist" aria-label="剖面类型">
        <button
          id="analysis-tab-profile"
          type="button"
          role="tab"
          :aria-selected="activeTab === 'profile'"
          :class="{ 'is-active': activeTab === 'profile' }"
          @click="activeTab = 'profile'"
        >
          纵剖面
        </button>
        <button
          id="analysis-tab-section"
          type="button"
          role="tab"
          :aria-selected="activeTab === 'section'"
          :class="{ 'is-active': activeTab === 'section' }"
          @click="activeTab = 'section'"
        >
          横断面
        </button>
      </div>

      <span v-show="!collapsed && hasChart && activeTab === 'profile'" class="panel-hint">
        点击断面编号定位
      </span>

      <button
        type="button"
        class="collapse-button"
        :aria-expanded="!collapsed"
        aria-controls="analysis-panel-body"
        :title="collapsed ? '展开剖面分析' : '收起剖面分析'"
        @click="toggleCollapsed"
      >
        <span>{{ collapsed ? '展开' : '收起' }}</span>
        <UiIcon :name="collapsed ? 'expand' : 'collapse'" :size="16" />
      </button>
    </header>

    <div id="analysis-panel-body" v-show="!collapsed" class="panel-body">
      <div
        ref="chartHost"
        class="chart-host"
        :class="{ 'is-invisible': !hasChart }"
        role="img"
        :aria-label="chartAriaLabel"
      ></div>

      <div v-if="!hasChart" class="chart-empty">
        <template v-if="activeTab === 'profile'">
          <p>当前路线暂无中线点，无法绘制纵剖面</p>
          <span>可在二维平面图中选择其他巷道</span>
        </template>
        <template v-else>
          <div class="empty-section-copy">
            <p>选择一个已测断面，查看横断面轮廓</p>
            <span v-if="quickSections.length > 0">也可以直接定位：</span>
            <span v-else>当前场景暂无可查看的断面</span>
          </div>
          <div v-if="quickSections.length > 0" class="quick-sections" aria-label="快速选择断面">
            <button
              v-for="section in quickSections"
              :key="section.id"
              type="button"
              :title="`定位断面 ${section.id}`"
              @click="selectQuickSection(section.id)"
            >
              {{ section.id }}
            </button>
          </div>
        </template>
      </div>

    </div>
  </section>
</template>

<style scoped>
.analysis-panel {
  display: flex;
  height: clamp(216px, 25vh, 248px);
  min-height: 0;
  flex-direction: column;
  overflow: hidden;
  border: 1px solid var(--line);
  border-radius: var(--radius-lg);
  background: var(--surface);
  transition: height 0.16s ease;
}

.analysis-panel.is-collapsed {
  height: 45px;
}

.analysis-panel.is-section {
  height: clamp(264px, 28vh, 286px);
}

.analysis-panel.is-section.is-collapsed {
  height: 45px;
}

.panel-head {
  display: flex;
  height: 45px;
  flex: 0 0 45px;
  align-items: center;
  gap: 18px;
  padding: 0 12px 0 16px;
  border-bottom: 1px solid var(--line);
}

.is-collapsed .panel-head {
  border-bottom-color: transparent;
}

.panel-heading {
  display: flex;
  min-width: 0;
  flex: 0 0 auto;
  align-items: center;
}

.panel-heading strong {
  color: var(--text-1);
  font-size: var(--font-md);
  font-weight: 600;
  letter-spacing: 0;
  line-height: 1.4;
}

.panel-tabs {
  display: inline-flex;
  align-self: stretch;
  flex: 0 0 auto;
  align-items: center;
  gap: 18px;
}

.panel-tabs button {
  position: relative;
  padding: 0 2px;
  border-radius: 0;
  color: var(--text-3);
  font-size: var(--font-sm);
  line-height: 1.4;
  transition: color 0.16s ease;
}

.panel-tabs button:hover {
  color: var(--text-1);
}

.panel-tabs button.is-active {
  color: var(--text-1);
}

.panel-tabs button.is-active::after {
  position: absolute;
  right: 0;
  bottom: -1px;
  left: 0;
  height: 2px;
  background: var(--accent);
  content: "";
}

.panel-hint {
  min-width: 0;
  flex: 1 1 auto;
  overflow: hidden;
  color: var(--text-3);
  font-size: var(--font-xs);
  line-height: 1.4;
  text-align: right;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.collapse-button {
  display: inline-flex;
  flex: 0 0 auto;
  align-items: center;
  gap: 4px;
  margin-left: auto;
  padding: 6px 4px;
  color: var(--text-3);
  font-size: var(--font-xs);
  line-height: 1.4;
  transition: color 0.16s ease;
}

.collapse-button:hover {
  color: var(--text-1);
}

.panel-body {
  position: relative;
  min-height: 0;
  flex: 1 1 auto;
  overflow: hidden;
}

.chart-host {
  position: absolute;
  inset: 0;
  transition: opacity 0.18s ease;
}

.chart-host.is-invisible {
  visibility: hidden;
  opacity: 0;
  pointer-events: none;
}

.chart-empty {
  position: absolute;
  inset: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 4px;
  padding: 12px 18px;
  color: var(--text-2);
  text-align: center;
}

.chart-empty p {
  color: var(--text-2);
  font-size: var(--font-sm);
}

.chart-empty span {
  color: var(--text-3);
  font-size: var(--font-xs);
}

.empty-section-copy {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.quick-sections {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 6px;
  margin-top: 6px;
}

.quick-sections button {
  padding: 4px 9px;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  color: var(--text-2);
  font-size: var(--font-xs);
  font-weight: 600;
  letter-spacing: 0.02em;
  line-height: 1.4;
  transition:
    color 0.16s ease,
    border-color 0.16s ease,
    background 0.16s ease;
}

.quick-sections button:hover {
  border-color: var(--accent-line);
  background: var(--accent-soft);
  color: var(--text-1);
}
</style>
