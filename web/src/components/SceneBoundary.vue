<script setup lang="ts">
import { onErrorCaptured, ref } from 'vue'
import UiIcon from './UiIcon.vue'

const emit = defineEmits<{
  (event: 'retry'): void
}>()

const failed = ref(false)

onErrorCaptured((error) => {
  console.error('三维场景渲染异常：', error)
  failed.value = true
  return false
})

function retry() {
  failed.value = false
  emit('retry')
}
</script>

<template>
  <div class="scene-boundary">
    <slot v-if="!failed" />
    <div v-else class="boundary-error" role="alert">
      <span class="error-icon"><UiIcon name="cube" :size="24" /></span>
      <strong>三维视图未能正常显示</strong>
      <p>可以重新加载三维视图，或切换到二维平面图继续查看。</p>
      <button type="button" @click="retry">
        <UiIcon name="refresh" :size="15" />
        重新加载三维视图
      </button>
    </div>
  </div>
</template>

<style scoped>
.scene-boundary {
  position: relative;
  width: 100%;
  height: 100%;
  min-height: 0;
}

.boundary-error {
  display: flex;
  width: 100%;
  height: 100%;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 9px;
  padding: 24px;
  color: var(--text-2);
  text-align: center;
  background:
    radial-gradient(520px 300px at 50% 40%, rgba(28, 83, 101, 0.24), transparent 68%),
    #071727;
}

.error-icon {
  display: grid;
  width: 46px;
  height: 46px;
  margin-bottom: 3px;
  place-items: center;
  color: var(--amber);
  border: 1px solid rgba(255, 189, 105, 0.25);
  border-radius: 13px;
  background: var(--amber-soft);
}

.boundary-error strong {
  color: var(--text-1);
  font-size: 15px;
  font-weight: 600;
}

.boundary-error p {
  max-width: 340px;
  color: var(--text-3);
  font-size: 12px;
}

.boundary-error button {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin-top: 7px;
  padding: 8px 13px;
  border: 1px solid rgba(62, 224, 197, 0.29);
  border-radius: 8px;
  background: rgba(62, 224, 197, 0.09);
  color: var(--accent-strong);
  font-size: 12px;
  transition:
    background 0.16s ease,
    border-color 0.16s ease;
}

.boundary-error button:hover {
  border-color: rgba(62, 224, 197, 0.5);
  background: rgba(62, 224, 197, 0.15);
}
</style>
