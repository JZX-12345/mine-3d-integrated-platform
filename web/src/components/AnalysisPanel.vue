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
  formatSigned,
  horizontalLength,
  isFiniteNumber,
  isPoint3,
  niceStep,
  projectPointToRoute,
  verticalDelta,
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

const summaryText = computed(() => {
  if (activeTab.value === 'section') {
    const section = selectedSection.value
    if (!section) return '未选择断面'
    return `${section.id} · 净宽 ${formatNumber(section.width, 2)} 米 · 净高 ${formatNumber(section.height, 2)} 米 · 里程 ${formatNumber(section.s, 1)} 米`
  }
  const route = activeRouteData.value
  if (!route) return '暂无路线'
  return `${route.name} ${route.id} · 水平 ${formatNumber(horizontalLength(route), 1)} 米 · 高差 ${formatSigned(verticalDelta(route), 1)} 米`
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
          color: isSelected ? '#68f3dc' : isTarget ? '#ffd078' : '#b4dce4',
          borderColor: isSelected ? '#effffb' : isTarget ? '#fff3d6' : '#0a1b2c',
          borderWidth: 1.6,
        },
        label: {
          color: isSelected ? '#062c29' : isTarget ? '#3d2908' : '#b2ced9',
          backgroundColor: isSelected ? '#67f1da' : isTarget ? '#ffd078' : 'rgba(8, 25, 40, 0.88)',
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
      backgroundColor: 'rgba(7, 20, 34, 0.96)',
      borderColor: 'rgba(122, 180, 201, 0.28)',
      borderWidth: 1,
      padding: [9, 11],
      textStyle: { color: '#d9eaf0', fontSize: 12, lineHeight: 19 },
      extraCssText: 'border-radius:9px;box-shadow:0 10px 28px rgba(0,6,15,.32);',
      axisPointer: {
        type: 'line',
        snap: true,
        lineStyle: { color: 'rgba(126, 190, 207, 0.32)', width: 1, type: 'dashed' },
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
      nameGap: 27,
      nameTextStyle: { color: '#7896a7', fontSize: 10.5 },
      axisLine: { lineStyle: { color: 'rgba(132, 178, 196, 0.28)' } },
      axisTick: { show: false },
      axisLabel: { color: '#7f9dad', fontSize: 10.5, margin: 9 },
      splitLine: { show: true, lineStyle: { color: 'rgba(125, 171, 191, 0.075)', type: 'dashed' } },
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
      nameTextStyle: { color: '#7896a7', fontSize: 10.5 },
      axisLine: { show: false },
      axisTick: { show: false },
      axisLabel: { color: '#7f9dad', fontSize: 10.5, margin: 9 },
      splitLine: { show: true, lineStyle: { color: 'rgba(125, 171, 191, 0.075)', type: 'dashed' } },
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
          label: {
            show: true,
            position: 'insideEndTop',
            distance: 5,
            color: '#a5f8eb',
            fontSize: 10,
            backgroundColor: 'rgba(8, 33, 44, 0.92)',
            padding: [3, 5],
            formatter: selected
              ? `${selected.id} · 里程 ${formatNumber(selected.s, 1)} 米`
              : '',
          },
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
          fontSize: 10,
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
      backgroundColor: 'rgba(7, 20, 34, 0.96)',
      borderColor: 'rgba(122, 180, 201, 0.28)',
      borderWidth: 1,
      padding: [9, 11],
      textStyle: { color: '#d9eaf0', fontSize: 12, lineHeight: 19 },
      extraCssText: 'border-radius:9px;box-shadow:0 10px 28px rgba(0,6,15,.32);',
      axisPointer: {
        type: 'cross',
        lineStyle: { color: 'rgba(126, 190, 207, 0.28)', width: 1, type: 'dashed' },
        crossStyle: { color: 'rgba(126, 190, 207, 0.28)', width: 1 },
        label: { backgroundColor: '#153a4c', color: '#d8eef3', fontSize: 10 },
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
      nameGap: 24,
      nameTextStyle: { color: '#7896a7', fontSize: 10.5 },
      axisLine: { lineStyle: { color: 'rgba(132, 178, 196, 0.28)' } },
      axisTick: { show: false },
      axisLabel: { color: '#7f9dad', fontSize: 10.5, margin: 8, formatter: (value: number) => Number(value).toFixed(1) },
      splitLine: { show: true, lineStyle: { color: 'rgba(125, 171, 191, 0.075)', type: 'dashed' } },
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
      nameTextStyle: { color: '#7896a7', fontSize: 10.5 },
      axisLine: { show: false },
      axisTick: { show: false },
      axisLabel: { color: '#7f9dad', fontSize: 10.5, margin: 9, formatter: (value: number) => Number(value).toFixed(1) },
      splitLine: { show: true, lineStyle: { color: 'rgba(125, 171, 191, 0.075)', type: 'dashed' } },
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
        <span class="heading-icon"><UiIcon name="cube" :size="16" /></span>
        <div class="heading-copy">
          <strong>剖面分析</strong>
          <span>与选中对象联动</span>
        </div>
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

      <div v-show="!collapsed" class="panel-summary" :title="summaryText">{{ summaryText }}</div>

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
          <span class="empty-line" aria-hidden="true"></span>
          <div>
            <p>当前路线暂无中线点，无法绘制纵剖面</p>
            <span>可在二维平面图中选择其他巷道</span>
          </div>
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

      <div v-if="hasChart" class="chart-note" aria-hidden="true">
        <template v-if="activeTab === 'profile'">点击断面编号可联动定位</template>
        <template v-else>按净宽、净高绘制的示意轮廓</template>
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
  background:
    linear-gradient(135deg, rgba(17, 42, 61, 0.3), transparent 46%),
    rgba(9, 24, 40, 0.9);
  box-shadow: 0 12px 36px rgba(0, 6, 15, 0.16);
  transition: height 0.24s ease;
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
  gap: 12px;
  padding: 0 10px 0 14px;
  border-bottom: 1px solid rgba(132, 179, 201, 0.11);
}

.is-collapsed .panel-head {
  border-bottom-color: transparent;
}

.panel-heading {
  display: flex;
  min-width: 0;
  flex: 0 0 auto;
  align-items: center;
  gap: 8px;
}

.heading-icon {
  display: grid;
  width: 26px;
  height: 26px;
  place-items: center;
  color: var(--accent);
  border: 1px solid rgba(62, 224, 197, 0.17);
  border-radius: 8px;
  background: rgba(62, 224, 197, 0.07);
}

.heading-copy {
  display: flex;
  align-items: baseline;
  gap: 8px;
  white-space: nowrap;
}

.heading-copy strong {
  color: var(--text-1);
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 0.02em;
}

.heading-copy span {
  color: var(--text-3);
  font-size: 10.5px;
}

.panel-tabs {
  display: inline-flex;
  flex: 0 0 auto;
  gap: 2px;
  padding: 3px;
  border: 1px solid rgba(131, 177, 197, 0.12);
  border-radius: 8px;
  background: rgba(5, 17, 29, 0.46);
}

.panel-tabs button {
  padding: 4px 10px;
  border-radius: 6px;
  color: var(--text-3);
  font-size: 11.5px;
  line-height: 1.35;
  transition:
    color 0.16s ease,
    background 0.16s ease;
}

.panel-tabs button:hover {
  color: var(--text-1);
}

.panel-tabs button.is-active {
  background: rgba(53, 113, 135, 0.3);
  color: #d9fff8;
  box-shadow: inset 0 0 0 1px rgba(102, 224, 207, 0.16);
}

.panel-summary {
  min-width: 0;
  flex: 1 1 auto;
  overflow: hidden;
  color: var(--text-3);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  text-align: right;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.collapse-button {
  display: inline-flex;
  flex: 0 0 auto;
  align-items: center;
  gap: 4px;
  padding: 6px 8px;
  border-radius: 7px;
  color: var(--text-2);
  font-size: 11.5px;
  transition:
    color 0.16s ease,
    background 0.16s ease;
}

.collapse-button:hover {
  background: rgba(67, 127, 151, 0.15);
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
  align-items: center;
  justify-content: center;
  gap: 18px;
  padding: 12px 18px;
  color: var(--text-2);
  font-size: 12.5px;
}

.chart-empty p {
  color: var(--text-2);
  font-size: 12.5px;
}

.chart-empty span:not(.empty-line) {
  color: var(--text-3);
  font-size: 11px;
}

.empty-line {
  display: inline-block;
  width: 52px;
  height: 26px;
  flex: 0 0 auto;
  border-bottom: 1.5px solid rgba(96, 205, 192, 0.5);
  border-radius: 0 0 50% 0;
  transform: skewY(-14deg);
  opacity: 0.8;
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
}

.quick-sections button {
  padding: 5px 9px;
  border: 1px solid rgba(113, 184, 198, 0.24);
  border-radius: 7px;
  background: rgba(21, 53, 73, 0.5);
  color: var(--text-2);
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.02em;
  transition:
    color 0.16s ease,
    border-color 0.16s ease,
    background 0.16s ease;
}

.quick-sections button:hover {
  border-color: rgba(62, 224, 197, 0.42);
  background: rgba(62, 224, 197, 0.1);
  color: var(--accent-strong);
}

.chart-note {
  position: absolute;
  top: 9px;
  right: 15px;
  z-index: 2;
  padding: 3px 7px;
  border: 1px solid rgba(131, 177, 197, 0.11);
  border-radius: 6px;
  background: rgba(8, 22, 37, 0.75);
  color: var(--text-3);
  font-size: 10px;
  line-height: 1.35;
  pointer-events: none;
}

@media (max-width: 1220px) {
  .heading-copy span,
  .panel-summary {
    display: none;
  }
}

@media (max-width: 900px) {
  .panel-head {
    gap: 8px;
  }
}
</style>
