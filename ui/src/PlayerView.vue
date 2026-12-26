<script setup lang="ts">
import { ref, watch, onMounted, onUnmounted } from 'vue'

const props = defineProps<{
  html: string
  enabled: boolean
  name: string
  format: string
  rate: number
  duration: number
  playing: boolean
  position: number
  compact: boolean
}>()
const emit = defineEmits<{ command: [seconds?: number] }>()
const frame = ref<HTMLIFrameElement>()
const height = ref(80)
const policy = `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; form-action 'none'; base-uri 'none'">`
// 页面只收到当前素材的展示信息。不发送路径、密钥、文件内容和其他素材的编号。
function publish() {
  const { name, format, rate, duration, playing, position, compact } = props
  frame.value?.contentWindow?.postMessage(
    { type: 'state', name, format, rate, duration, playing, position, compact },
    '*',
  )
}
watch(
  () => [
    props.position,
    props.playing,
    props.duration,
    props.name,
    props.format,
    props.rate,
  ],
  publish,
)
function receive(event: MessageEvent) {
  if (!frame.value || event.source !== frame.value.contentWindow) return
  const msg = event.data
  // 只接受当前窗口的有限命令。操作对象由外层绑定，不能从插件传入路径或文件编号。
  if (msg?.type === 'resize' && Number.isFinite(msg.height)) {
    height.value = Math.max(32, Math.min(240, msg.height))
  } else if (msg?.type === 'toggle') {
    emit('command')
  } else if (msg?.type === 'seek' && Number.isFinite(msg.seconds)) {
    emit('command', Math.max(0, Math.min(msg.seconds, props.duration)))
  }
}
onMounted(() => window.addEventListener('message', receive))
onUnmounted(() => window.removeEventListener('message', receive))
</script>
<template>
  <iframe
    v-if="html && enabled"
    ref="frame"
    class="player-view"
    :title="'试听 ' + name"
    :style="{ height: height + 'px' }"
    sandbox="allow-scripts"
    :srcdoc="policy + html"
    @load="publish"
  />
  <span v-else class="unavailable"
    >{{ name }} · 请在插件管理启用播放引擎和界面</span
  >
</template>
<style scoped>
.player-view,
.unavailable {
  display: block;
  flex: 1;
  min-width: 0;
  border: none;
  width: 100%;
}
.unavailable {
  font-size: 13px;
  color: var(--muted);
  white-space: normal;
  overflow-wrap: anywhere;
}
</style>
