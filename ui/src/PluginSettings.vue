<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
type Value = boolean | number | string | null
type Option = {
  key: string
  label: string
  type: string
  min: number | null
  max: number | null
  required: boolean
  options: string[]
  when: Record<string, string>
}
export type Page = {
  fields: Option[]
  values: Record<string, Value>
  html: string
  defaults: Record<string, boolean>
  fixed: string[]
  models: Record<string, string>
  model: string
}
const props = defineProps<{ plugin: string; page: Page }>()
const emit = defineEmits<{ close: []; saved: [message: string] }>()
const values = ref({ ...props.page.values })
// 主程序托管默认项。自定义页面只接收插件自己声明的普通表单字段。
const defaults = ref({ ...props.page.defaults })
const model = ref(props.page.model)
const titles: Record<string, string> = {
  playback: '设为默认播放引擎',
  player_ui: '设为默认播放界面',
  music: '设为默认音乐生成服务',
}
const frame = ref<HTMLIFrameElement>()
const error = ref('')
const saving = ref(false)
// 密码与服务地址始终由主程序绘制，插件页面只接触它自己的普通配置。
const protectedField = (f: Option) => ['password', 'url'].includes(f.type)
const nativeFields = computed(() =>
  props.page.fields.filter((f) =>
    (!props.page.html || protectedField(f)) &&
    Object.entries(f.when).every(([key, value]) => values.value[key] === value)
  ),
)
const customFields = props.page.fields.filter((f) => !protectedField(f))
const policy =
  "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; form-action 'none'; base-uri 'none'\">"
function init() {
  const initial = Object.fromEntries(
    customFields.map((f) => [f.key, values.value[f.key]]),
  )
  frame.value?.contentWindow?.postMessage(
    { type: 'init', values: initial },
    '*',
  )
}
function receive(event: MessageEvent) {
  if (
    !frame.value ||
    event.source !== frame.value.contentWindow ||
    event.data?.type !== 'edit'
  )
    return
  // 不执行子页面发来的指令，只接受声明过的草稿值。保存需要用户主动点击。
  for (const field of customFields) {
    const value = event.data.values?.[field.key]
    if (['string', 'number', 'boolean'].includes(typeof value))
      values.value[field.key] = value
  }
}
onMounted(() => window.addEventListener('message', receive))
onUnmounted(() => window.removeEventListener('message', receive))
async function save() {
  if (saving.value) return
  saving.value = true
  try {
    const result = await window.pywebview.api.save_plugin(
      props.plugin,
      values.value,
      defaults.value,
      model.value,
    )
    if (result.error) {
      error.value = result.error
      return
    }
    emit(
      'saved',
      result.temporary
        ? '钥匙串不可用，新密钥仅本次运行有效'
        : '设置已保存，下次使用时生效',
    )
  } finally {
    saving.value = false
  }
}
</script>
<template>
  <form class="key-form" @submit.prevent="save">
    <div
      v-for="kind in Object.keys(defaults).filter((k) => k !== 'music')"
      :key="kind"
      class="row"
    >
      <label :for="kind">{{ titles[kind] }}</label>
      <button
        type="button"
        role="switch"
        :id="kind"
        :aria-label="titles[kind]"
        :aria-checked="defaults[kind]"
        :disabled="page.fixed.includes(kind)"
        @click="defaults[kind] = !defaults[kind]"
      >
        <em />
      </button>
    </div>
    <iframe
      v-if="page.html"
      ref="frame"
      title="插件自定义设置"
      sandbox="allow-scripts"
      :srcdoc="policy + page.html"
      @load="init"
    />
    <template v-for="f in nativeFields" :key="f.key">
      <label :for="'opt-' + f.key">{{ f.label }}</label>
      <select
        v-if="f.type === 'select'"
        :id="'opt-' + f.key"
        v-model="values[f.key]"
      >
        <option v-for="o in f.options">{{ o }}</option>
      </select>
      <input
        v-else-if="f.type === 'boolean'"
        :id="'opt-' + f.key"
        type="checkbox"
        v-model="values[f.key]"
      />
      <div v-else class="key-field">
        <input
          v-if="f.type === 'number'"
          type="number"
          :id="'opt-' + f.key"
          :min="f.min ?? undefined"
          :max="f.max ?? undefined"
          step="any"
          v-model.number="values[f.key]"
        />
        <input
          v-else
          :type="f.type"
          :id="'opt-' + f.key"
          autocomplete="off"
          spellcheck="false"
          v-model="values[f.key]"
          :placeholder="
            f.type === 'password' ? '留空沿用该地址已保存的密钥' : ''
          "
        />
      </div>
    </template>
    <template v-if="model">
      <div class="row">
        <label for="music-model">音乐生成模型</label>
        <select id="music-model" v-model="model">
          <option v-for="(name, key) in page.models" :key="key" :value="key">
            {{ name }}
          </option>
        </select>
      </div>
      <div class="row">
        <label for="music">{{ titles.music }}</label>
        <button
          type="button"
          role="switch"
          id="music"
          :aria-label="titles.music"
          :aria-checked="defaults.music"
          @click="defaults.music = !defaults.music"
        >
          <em />
        </button>
      </div>
    </template>
    <p v-if="error" class="key-error" role="alert">{{ error }}</p>
    <div class="key-actions">
      <button type="button" @click="emit('close')">返回</button
      ><button type="submit" :disabled="saving">保存</button>
    </div>
  </form>
</template>
<style scoped>
iframe {
  margin-top: 16px;
  border: 0;
  width: 100%;
  height: 180px;
  display: block;
}
</style>
