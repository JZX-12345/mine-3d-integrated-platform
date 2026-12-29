<script setup lang="ts">
import { onErrorCaptured, ref, type Component } from 'vue'
import type { Snapshot } from '../topics'

defineProps<{ panel: Component; snapshot: Snapshot }>()
const failed = ref(false)
onErrorCaptured(() => {
  failed.value = true
  return false
})
</script>

<template>
  <p v-if="failed" role="alert">专题面板加载失败，请刷新重试。</p>
  <component v-else :is="panel" :snapshot="snapshot" />
</template>
