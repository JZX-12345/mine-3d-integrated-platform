<script setup lang="ts">
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref, shallowRef, type Component } from 'vue'
import MineScene from './MineScene.vue'
import SceneBoundary from './components/SceneBoundary.vue'
import UiIcon from './components/UiIcon.vue'
import TopicPanel from './components/TopicPanel.vue'
import { request, type Download, type Result, type Topic } from './topics'

const views = ['全景', '地面', '地下']
const view = ref('全景')
const topics = ref<Topic[]>([])
const current = ref('')
const result = shallowRef<Result>()
const question = ref('')
const useAI = ref(false)
const reply = ref('')
const files = ref<Download[]>([])
const pending = ref('')
const error = ref('')
const enabled = computed(() => !!result.value && !pending.value)
const panels = import.meta.glob<{ default: Component }>('./modules/*/Panel.vue')
const panel = computed(() => {
  const load = panels['./modules/' + current.value + '/Panel.vue']
  return load ? defineAsyncComponent(load) : null
})
let controller: AbortController | undefined

async function run(label: string, task: (signal: AbortSignal) => Promise<void>) {
  controller?.abort()
  controller = new AbortController()
  const { signal } = controller
  error.value = ''
  pending.value = label
  try {
    await task(signal)
  } catch (err) {
    if (!signal.aborted) error.value = err instanceof Error ? err.message : '请求失败'
  } finally {
    if (!signal.aborted) pending.value = ''
  }
}

function load(refresh = false) {
  result.value = undefined
  reply.value = question.value = ''
  files.value = []
  useAI.value = false
  void run('读取专题', async signal => {
    if (refresh) {
      const list = await request<Topic[]>('topics', signal)
      if (signal.aborted) return
      topics.value = list
      if (!list.some(item => item.id === current.value)) current.value = list[0]?.id ?? ''
    }
    if (current.value) {
      const next = await request<Result>('topics/' + current.value, signal)
      if (!signal.aborted) result.value = next
    }
  })
}

function submit(kind: 'query' | 'map' | 'report' | 'report_map') {
  if (!enabled.value || !result.value) return
  const selection = { topic_id: current.value, revision: result.value.revision }
  if (kind === 'query') {
    if (!question.value.trim()) return
    reply.value = ''
    void run('正在查询', async signal => {
      const res = await request<{ mode: string; answer: string }>('query', signal, {
        ...selection, text: question.value.trim(), use_ai: useAI.value,
      })
      if (!signal.aborted) reply.value = res.mode + ' · ' + res.answer
    })
  } else {
    void run('正在生成文件', async signal => {
      const res = await request<{ files: Download[] }>('exports', signal, { ...selection, kind })
      if (!signal.aborted) files.value = [...res.files, ...files.value]
    })
  }
}

onMounted(() => load(true))
onBeforeUnmount(() => controller?.abort())
</script>

<template>
  <header>
    <UiIcon name="arch" :size="25" />
    <h1>矿井空间信息平台</h1>
    <span class="badge">三维示意模型</span>
    <nav aria-label="场景视角">
      <button v-for="item in views" :key="item" :aria-pressed="view === item" @click="view = item">{{ item }}</button>
    </nav>
  </header>
  <main>
    <SceneBoundary>
      <MineScene :points="result?.data.points ?? []" :targets="[]" :view="view" />
    </SceneBoundary>
    <aside class="sidebar scroll-slim">
      <section>
        <div class="row">
          <h2>专题数据</h2>
          <button @click="load(true)"><UiIcon name="refresh" :size="14" />刷新</button>
        </div>
        <select v-if="topics.length" v-model="current" aria-label="选择专题" @change="load()">
          <option v-for="item in topics" :key="item.id" :value="item.id">{{ item.name }}（{{ item.unit }}）</option>
        </select>
        <template v-if="result">
          <strong>{{ result.data.demo ? '模拟数据 · ' : '' }}{{ result.data.epoch }} · {{ result.data.points.length }} 个点</strong>
          <p>来源 · {{ result.data.source }}<br>算法 · {{ result.data.algorithm }}</p>
          <p>蓝色为观测点，橙色为异常，灰色为缺测。点位透视显示。</p>
          <TopicPanel v-if="panel" :key="current" :panel="panel" :snapshot="result.data" />
        </template>
        <p v-else-if="!pending && !error">暂无专题接入。接入后可查询数据、制图和生成报告。</p>
        <p v-if="pending" role="status">{{ pending }}…</p>
        <p v-if="error" role="alert">{{ error }}</p>
      </section>
      <section>
        <h2>智能问答</h2>
        <form @submit.prevent="submit('query')">
          <textarea v-model="question" :disabled="!enabled" maxlength="500" aria-label="专题问题" placeholder="输入点号，或询问平均值、极值、缺测情况…" />
          <div class="row">
            <label><input v-model="useAI" type="checkbox" :disabled="!enabled"> DeepSeek 识别问题</label>
            <button class="send" :disabled="!enabled || !question.trim()">发送</button>
          </div>
        </form>
        <p>{{ useAI ? '配置密钥后仅发送问题文本，请勿填写敏感信息。' : '默认本地查询，问答不会生成文件。' }}</p>
        <div v-if="reply" role="status">{{ reply }}</div>
      </section>
      <section>
        <h2>制图与报告</h2>
        <div class="actions">
          <button :disabled="!enabled || !result?.data.points.length" @click="submit('map')">专题图</button>
          <button :disabled="!enabled || !result?.data.points.length" @click="submit('report')">文字简报</button>
          <button :disabled="!enabled || !result?.data.points.length" @click="submit('report_map')">图文报告</button>
        </div>
        <p>按当前专题生成，不覆盖历史文件。</p>
        <a v-for="file in files" :key="file.url" :href="file.url" :download="file.name">{{ file.name }}</a>
      </section>
    </aside>
  </main>
</template>

<style scoped>
header, nav, button, .row, .actions, label { display: flex; align-items: center; gap: 8px; }
header { height: 58px; padding: 0 20px; border-bottom: 1px solid var(--line); }
h1 { font-size: var(--font-lg); }
h2 { font-size: var(--font-md); }
.badge { margin-left: 8px; color: var(--amber); font-size: var(--font-xs); }
nav { margin-left: auto; gap: 4px; }
button, textarea, select {
  background: var(--surface-raised); border: 1px solid var(--line-strong);
  border-radius: var(--radius-sm); padding: 7px 12px;
}
button { justify-content: center; }
button:hover:enabled { border-color: var(--text-3); }
button:disabled { opacity: .45; }
button[aria-pressed=true] { color: var(--accent); background: var(--accent-soft); border-color: var(--accent-line); }
main { height: calc(100% - 58px); display: grid; grid-template-columns: minmax(0,1fr) 364px; }
.sidebar { overflow: auto; padding: 0 20px; background: var(--surface); border-left: 1px solid var(--line); overflow-wrap: anywhere; }
section { padding: 20px 0; display: grid; grid-template-columns: minmax(0,1fr); gap: 12px; }
section + section { border-top: 1px solid var(--line); }
.row { justify-content: space-between; }
textarea, select { width: 100%; }
textarea { resize: vertical; min-height: 82px; margin-bottom: 8px; }
label, p { color: var(--text-2); font-size: var(--font-xs); }
.send { background: var(--accent); color: var(--accent-ink); padding-inline: 20px; }
.actions button { flex: 1; padding-inline: 4px; }
[role=alert] { color: var(--danger); }
a { color: var(--accent); font-size: var(--font-xs); }
</style>
