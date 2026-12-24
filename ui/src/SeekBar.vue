<script setup lang="ts">
import { computed, ref } from 'vue'

const props = defineProps<{ duration: number; position: number }>()
const emit = defineEmits<{ seek: [seconds: number] }>()
// 拖动时先显示手指选中的时间，松开后只向播放器提交一次跳转。
const preview = ref<number>()
const shown = computed(() =>
  Math.min(props.duration, preview.value ?? props.position),
)
function time(n: number) {
  return Math.floor(n / 60) + ':' + String(Math.floor(n % 60)).padStart(2, '0')
}
function commit(e: Event) {
  emit('seek', (e.target as HTMLInputElement).valueAsNumber)
  preview.value = undefined
}
</script>

<template>
  <label class="seek">
    {{ time(shown) }}
    <input
      type="range"
      min="0"
      :max="duration"
      step="any"
      :value="shown"
      aria-label="播放进度"
      :aria-valuetext="time(shown) + ' / ' + time(duration)"
      :style="{ '--played': (duration ? (shown / duration) * 100 : 0) + '%' }"
      @input="preview = ($event.target as HTMLInputElement).valueAsNumber"
      @change="commit"
      @pointercancel="preview = undefined"
      @blur="preview = undefined"
    />
    {{ time(duration) }}
  </label>
</template>

<style scoped>
.seek {
  display: flex;
  align-items: center;
  gap: 9px;
  margin-top: 6px;
  color: var(--muted);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}
.source-seek {
  max-width: 320px;
  margin-left: auto;
}
input {
  appearance: none;
  flex: 1;
  min-width: 0;
  margin: 0;
  height: 20px;
  background: transparent;
  cursor: pointer;
  accent-color: var(--accent);
}
input::-webkit-slider-runnable-track {
  height: 4px;
  border-radius: 4px;
  background: linear-gradient(
    to right,
    var(--accent) var(--played),
    #e5e5f3 var(--played)
  );
}
input::-webkit-slider-thumb {
  appearance: none;
  width: 12px;
  height: 12px;
  margin-top: -4px;
  border-radius: 50%;
  background: var(--accent);
  box-shadow: 0 0 0 2px white;
}
input:hover::-webkit-slider-thumb {
  box-shadow: 0 0 0 4px #5956df22;
}
</style>
