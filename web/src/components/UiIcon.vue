<script setup lang="ts">
import type { IconName } from '../utils/icons'

const props = withDefaults(defineProps<{ name: IconName; size?: number }>(), {
  size: 18,
})

const ICONS: Record<IconName, string[]> = {
  arch: ['M4 20V10a8 8 0 0 1 16 0v10h-5v-9a3 3 0 0 0-6 0v9z', 'M2 20h20'],
  arrow: ['M5 12h14', 'm13 6 6 6-6 6'],
  briefing: ['M7 3h10l3 3v15H7z', 'M10 9h6', 'M10 13h6', 'M10 17h4'],
  chevron: ['m6 9 6 6 6-6'],
  close: ['M6 6l12 12', 'M18 6 6 18'],
  collapse: ['m7 14 5-5 5 5', 'M5 20h14'],
  cube: ['m12 3 8 4.5v9L12 21l-8-4.5v-9z', 'm4 7.5 8 4.5 8-4.5', 'M12 12v9'],
  document: ['M6 3h8l4 4v14H6z', 'M14 3v5h4', 'M9 12h6', 'M9 16h6'],
  download: ['M12 3v12', 'm7 10 5 5 5-5', 'M5 21h14'],
  expand: ['m7 10 5 5 5-5', 'M5 4h14'],
  fit: ['M8 4H4v4', 'M16 4h4v4', 'M8 20H4v-4', 'M16 20h4v-4', 'M9 12h6', 'M12 9v6'],
  fullscreen: ['M9 4H4v5', 'M15 4h5v5', 'M9 20H4v-5', 'M15 20h5v-5'],
  'fullscreen-exit': ['M4 9h5V4', 'M20 9h-5V4', 'M4 15h5v5', 'M20 15h-5v5'],
  locate: ['M12 21s6-5.2 6-11a6 6 0 1 0-12 0c0 5.8 6 11 6 11z', 'M12 12.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5z'],
  map: ['m3 6 6-3 6 3 6-3v15l-6 3-6-3-6 3z', 'M9 3v15', 'M15 6v15'],
  minus: ['M5 12h14'],
  pin: ['M12 21s6-5.2 6-11a6 6 0 1 0-12 0c0 5.8 6 11 6 11z', 'M12 12.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5z'],
  plus: ['M12 5v14', 'M5 12h14'],
  refresh: ['M20 7v5h-5', 'M4 17v-5h5', 'M6.2 8.2A7 7 0 0 1 19 11', 'M17.8 15.8A7 7 0 0 1 5 13'],
  search: ['M10.8 18a7.2 7.2 0 1 0 0-14.4 7.2 7.2 0 0 0 0 14.4z', 'm16.2 16.2 4.3 4.3'],
  send: ['m21 3-7.2 18-3.7-7.1L3 10.2z', 'M10.1 13.9 21 3'],
  spark: ['m12 3 1.6 5.4L19 10l-5.4 1.6L12 17l-1.6-5.4L5 10l5.4-1.6z', 'm19 16 .7 2.3L22 19l-2.3.7L19 22l-.7-2.3L16 19l2.3-.7z'],
  warning: ['M12 3 2.8 20h18.4z', 'M12 9v5', 'M12 17h.01'],
}
</script>

<template>
  <svg
    class="ui-icon"
    :width="props.size"
    :height="props.size"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    stroke-width="1.8"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true"
    focusable="false"
  >
    <path v-for="(d, index) in ICONS[props.name]" :key="index" :d="d" />
  </svg>
</template>

<style scoped>
.ui-icon {
  display: block;
  flex: 0 0 auto;
}
</style>
