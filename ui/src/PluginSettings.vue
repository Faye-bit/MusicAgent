<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { X } from 'lucide-vue-next'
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
const props = defineProps<{ plugin: string; name: string; page: Page }>()
const emit = defineEmits<{ close: []; saved: [message: string] }>()
const values = ref({ ...props.page.values })
// 主程序托管默认项。自定义页面只接收插件自己声明的普通表单字段。
const defaults = ref({ ...props.page.defaults })
const model = ref(props.page.model)
const titles: Record<string, string> = {
  playback: '默认播放引擎',
  player_ui: '默认播放界面',
  music: '默认音乐生成服务',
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
// 原生模态窗口限制键盘焦点，避免操作设置时误触下层的插件开关。
const dialog = ref<HTMLDialogElement>()
onMounted(() => {
  window.addEventListener('message', receive)
  dialog.value?.showModal()
})
function cancel() {
  if (saving.value) return
  dialog.value?.close()
  emit('close')
}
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
    dialog.value?.close()
    emit(
      'saved',
      result.temporary
        ? '钥匙串不可用，新密钥仅本次运行有效'
        : '设置已保存',
    )
  } finally {
    saving.value = false
  }
}
</script>
<template>
  <dialog
    ref="dialog"
    class="dialog plugin-settings"
    aria-labelledby="plugin-heading"
    @cancel.prevent="cancel"
    @keydown.esc.stop
    @click.self="cancel"
  >
    <form class="key-form" @submit.prevent="save">
      <div class="heading">
        <h2 id="plugin-heading">{{ name }}</h2>
        <button type="button" aria-label="关闭设置" :disabled="saving" @click="cancel"><X /></button>
      </div>
      <div class="options">
        <iframe
          v-if="page.html"
          ref="frame"
          title="插件自定义设置"
          sandbox="allow-scripts"
          :srcdoc="policy + page.html"
          @load="init"
        />
        <div
          v-for="f in nativeFields"
          :key="f.key"
          class="option"
          :class="{ stacked: !['number', 'select', 'boolean'].includes(f.type) }"
        >
          <label :for="'opt-' + f.key">{{ f.label }}</label>
          <select v-if="f.type === 'select'" :id="'opt-' + f.key" v-model="values[f.key]">
            <option v-for="o in f.options" :key="o">{{ o }}</option>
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
            />
          </div>
        </div>
        <div v-if="model" class="option">
          <label for="music-model">音乐生成模型</label>
          <select id="music-model" v-model="model">
            <option v-for="(title, key) in page.models" :key="key" :value="key">
              {{ title }}
            </option>
          </select>
        </div>
        <div v-if="Object.keys(defaults).length" class="defaults">
          <div v-for="(_, kind) in defaults" :key="kind" class="option">
            <label :for="kind">{{ titles[kind] }}</label>
            <button
              type="button"
              role="switch"
              :id="kind"
              :aria-label="titles[kind]"
              :aria-checked="defaults[kind]"
              :disabled="kind !== 'music' && page.fixed.includes(kind)"
              @click="defaults[kind] = !defaults[kind]"
            >
              <em />
            </button>
          </div>
        </div>
        <p v-if="error" class="key-error" role="alert">{{ error }}</p>
      </div>
      <div class="key-actions">
        <button type="button" :disabled="saving" @click="cancel">取消</button>
        <button type="submit" :disabled="saving">保存</button>
      </div>
    </form>
  </dialog>
</template>
<style scoped>
.plugin-settings {
  width: min(500px, 90vw);
  padding: 0;
  border: 0;
  color: inherit;
  overflow: hidden;
}
.plugin-settings::backdrop {
  background: #19163640;
}
form {
  display: flex;
  flex-direction: column;
  max-height: 85vh;
}
.heading, .option {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
}
.heading {
  padding: 15px 18px 15px 24px;
  border-bottom: 1px solid var(--line);
}
.options {
  padding: 18px 24px;
  overflow: auto;
  overscroll-behavior: contain;
}
.option {
  min-height: 42px;
}
.option + .option {
  margin-top: 12px;
}
.stacked {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 7px;
}
label {
  font-weight: 500;
}
select {
  max-width: 62%;
  min-height: 36px;
}
input[type=number] {
  width: 88px;
  text-align: right;
}
input[type=checkbox] {
  accent-color: var(--accent);
}
.defaults {
  padding: 4px 14px;
  border-radius: 10px;
  background: #f5f5fc;
}
* + .defaults, .key-error {
  margin-top: 16px;
}
.defaults .option + .option {
  margin: 0;
  border-top: 1px solid var(--line);
}
.key-actions {
  margin: 0;
  padding: 14px 24px;
  border-top: 1px solid var(--line);
}
iframe {
  border: 0;
  width: 100%;
  height: 180px;
  display: block;
}
</style>
