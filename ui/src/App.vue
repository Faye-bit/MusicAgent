<script setup lang="ts">
import PluginSettings, { type Page } from './PluginSettings.vue'
import SeekBar from './SeekBar.vue'
import { ref, computed, nextTick, onMounted } from 'vue'
import {
  AudioLines,
  Plus,
  MessageSquare,
  Blocks,
  Settings2,
  Paperclip,
  ArrowUp,
  X,
  Scissors,
  ChartNoAxesColumn,
  Repeat2,
  Play,
  Square,
  Download,
  Check,
  LoaderCircle,
  FileAudio2,
  ArrowUpRight,
  CircleAlert,
  Eye,
  EyeOff,
} from 'lucide-vue-next'

type AudioFile = {
  id: string
  name: string
  type: string
  file_id?: string
  content?: unknown
  format: string
  metadata: { duration_seconds: number; sample_rate_hz: number }
}
type Task = {
  id: string
  prompt: string
  reply: string
  status: string
  selected: string[]
  files: AudioFile[]
  logs: {
    title: string
    state: string
    message: string
    params: Record<string, unknown>
  }[]
  plan: string[]
}
type Plugin = {
  id: string
  name: string
  version: string
  error: string
  enabled: boolean
  tools: string[]
  player: boolean
  configurable: boolean
  network: boolean
  paid: boolean
}
type Approval = {
  id: string
  plugin: string
  provider: string
  tool: string
  endpoints: string[]
  cost: string
  paid: boolean
  network: boolean
  inputs: { name: string; id: string; type: string }[]
  params: Record<string, unknown>
  options: Record<string, unknown>
}
type Info = {
  extendedImports: boolean
  player: string
  players: string[]
  model: string
  configured: boolean
  keySource: string
  base: string
  sessions: { id: string; title: string }[]
  plugins: Plugin[]
  settings: Record<string, boolean>
}
interface Bridge {
  info(): Promise<Info>
  save_model(
    address: string,
    model: string,
    value: string,
  ): Promise<{ error?: string; persisted?: boolean }>
  state(
    session: string,
  ): Promise<{ tasks: Task[]; active: string; approval: Approval | null }>
  plugin_page(id: string): Promise<Page>
  save_plugin(
    id: string,
    values: Page['values'],
  ): Promise<{ error?: string; temporary?: boolean }>
  select_player(id: string): Promise<string>
  decide(token: string, allow: boolean): Promise<void>
  toggle(id: string, enabled: boolean): Promise<void>
  choose(session: string): Promise<{ items: AudioFile[]; error?: string }>
  discard(id: string): Promise<void>
  submit(session: string, prompt: string, ids: string[]): Promise<string>
  cancel(): Promise<void>
  play(session: string, id: string, seconds: number): Promise<void>
  playback(): Promise<{ id: string; seconds: number }>
  export(session: string, id: string): Promise<string>
}
declare global {
  interface Window {
    pywebview: { api: Bridge }
  }
}
const bridge = () => window.pywebview.api
const fresh = () =>
  crypto
    .getRandomValues(new Uint8Array(8))
    .reduce((s, n) => s + n.toString(16).padStart(2, '0'), '')
const info = ref<Info>()
const approval = ref<Approval | null>(null)
const editing = ref<{ plugin: Plugin; page: Page }>()
async function settings(plugin: Plugin) {
  editing.value = { plugin, page: await bridge().plugin_page(plugin.id) }
}
async function selectPlayer(event: Event) {
  const message = await bridge().select_player(
    (event.target as HTMLSelectElement).value,
  )
  await readPosition()
  await load()
  if (message) notify(message)
}
async function decide(allow: boolean) {
  const token = approval.value?.id
  if (!token) return
  await bridge().decide(token, allow)
  if (approval.value?.id === token) approval.value = null
}
function saved(message: string) {
  closePanel()
  notify(message)
}
const session = ref(fresh()),
  tasks = ref<Task[]>([]),
  selected = ref<AudioFile[]>([])
const prompt = ref(''),
  panel = ref(''),
  notice = ref(''),
  active = ref(''),
  playing = ref(''),
  position = ref(0)
// 密钥输入仅用于本次提交，不写入浏览器存储。切换面板时清空。
const address = ref('')
const modelName = ref('')
const apiKey = ref('')
const reveal = ref(false)
const saving = ref(false)
const keyError = ref('')
const keyInput = ref<HTMLInputElement>()
// 只有同一服务能沿用现有密钥，后端保存时还会独立检查地址。
const sameService = computed(
  () =>
    address.value
      .trim()
      .replace(/\/+$/, '')
      .replace(/\/chat\/completions$/, '') === info.value?.base,
)
const canReuse = computed(() => sameService.value && info.value?.configured)
const canSave = computed(
  () =>
    address.value.trim() &&
    modelName.value.trim() &&
    (apiKey.value.trim() || (canReuse.value && !apiKey.value)),
)
function closePanel() {
  editing.value = undefined
  if (saving.value) return
  apiKey.value = ''
  reveal.value = false
  keyError.value = ''
  panel.value = ''
}
async function configure() {
  if (!info.value) return
  address.value = info.value.base
  modelName.value = info.value.model
  panel.value = '模型配置'
  await nextTick()
  keyInput.value?.focus()
}
async function saveModel() {
  if (saving.value || !canSave.value) return
  saving.value = true
  keyError.value = ''
  try {
    const result = await bridge().save_model(
      address.value,
      modelName.value,
      apiKey.value,
    )
    if (result.error) {
      keyError.value = result.error
      return
    }
    apiKey.value = ''
    reveal.value = false
    await load()
    address.value = info.value?.base ?? address.value
    if (!result.persisted) {
      keyError.value =
        '地址和模型已保存。无法写入钥匙串，新密钥仅本次运行有效。'
      return
    }
    panel.value = ''
    notify('模型配置已保存')
  } catch {
    keyError.value = '未能确认保存结果，请重试。'
  } finally {
    saving.value = false
  }
}
const sending = ref(false),
  cancelling = ref(false),
  scroll = ref<HTMLElement>(),
  editor = ref<HTMLTextAreaElement>()
const current = computed(() =>
  info.value?.sessions.find((s) => s.id === session.value),
)
const busy = computed(() => sending.value || !!active.value)
const examples = [
  {
    icon: Scissors,
    title: '剪辑音频',
    text: '截取第 30 到 60 秒，最后 3 秒淡出，保存为 MP3',
  },
  {
    icon: ChartNoAxesColumn,
    title: '分析节奏',
    text: '估算这段音频的速度，告诉我每分钟有多少拍',
  },
  {
    icon: Repeat2,
    title: '拼接录音',
    text: '按添加顺序拼接这些录音，保存为 WAV',
  },
]
let timer: number
function notify(text: string) {
  notice.value = text
  clearTimeout(timer)
  timer = window.setTimeout(() => (notice.value = ''), 4500)
}
async function load() {
  info.value = await bridge().info()
}
async function refresh(bottom = false) {
  const id = session.value
  const state = await bridge().state(id)
  if (id !== session.value) return
  const finished = active.value && !state.active
  approval.value = state.approval
  active.value = state.active
  tasks.value = state.tasks
  if (finished) {
    cancelling.value = false
    await load()
  }
  if (bottom || finished) {
    await nextTick()
    scroll.value?.scrollTo(0, scroll.value.scrollHeight)
  }
}
// 切换会话时释放尚未提交的文件副本，历史任务的文件仍留在工作空间。
async function open(id: string) {
  if (sending.value || id === session.value) return
  for (const a of selected.value) await bridge().discard(a.id)
  await play('')
  selected.value = []
  prompt.value = ''
  session.value = id
  tasks.value = []
  await refresh(true)
  editor.value?.focus()
}
async function choose() {
  const result = await bridge().choose(session.value)
  selected.value.push(...result.items)
  if (result.error) notify(result.error)
  editor.value?.focus()
}
async function remove(a: AudioFile) {
  await bridge().discard(a.id)
  selected.value = selected.value.filter((x) => x.id !== a.id)
}
function reuse(a: AudioFile) {
  if (!selected.value.some((x) => x.id === a.id)) selected.value.push(a)
  editor.value?.focus()
}
// 提交只发送素材编号，界面无需读取二进制音频或访问模型密钥。
async function send() {
  if (busy.value || !prompt.value.trim()) return
  if (!info.value?.configured) {
    await configure()
    return
  }
  sending.value = true
  try {
    const error = await bridge().submit(
      session.value,
      prompt.value,
      selected.value.map((a) => a.id),
    )
    if (error) {
      notify(error)
      return
    }
    prompt.value = ''
    selected.value = []
    await load()
    await refresh(true)
  } finally {
    sending.value = false
  }
}
async function toggle(p: Plugin) {
  await bridge().toggle(p.id, !(info.value?.settings[p.id] ?? p.enabled))
  await load()
}
// 拖动和切换文件后，丢弃操作前发出的旧进度查询，避免滑块跳回原位。
let revision = 0
async function readPosition() {
  const version = revision
  const state = await bridge().playback()
  if (version === revision) {
    playing.value = state.id
    position.value = state.seconds
  }
}
async function play(id: string, seconds?: number) {
  const version = ++revision
  const target = seconds === undefined && playing.value === id ? '' : id
  await bridge().play(session.value, target, seconds ?? 0)
  if (version === revision) await readPosition()
}
function sources(t: Task) {
  return t.selected
    .map((id) => tasks.value.flatMap((x) => x.files).find((x) => x.id === id))
    .filter((x): x is AudioFile => !!x)
}
function outputs(t: Task) {
  // 尚在编辑时先隐藏成果卡片，以免把最后一个中间文件当成最终导出。
  if (['排队中', '规划中', '重新规划', '执行中', '等待授权'].includes(t.status))
    return []
  return t.files.filter((a) => a.type === 'audio' && !t.selected.includes(a.id))
}
onMounted(() => {
  window.addEventListener('unhandledrejection', () =>
    notify('操作失败，请检查文件与应用配置'),
  )
  async function ready() {
    await load()
    await refresh()
    // 仅在任务执行时读取会话，试听进度单独更新。
    setInterval(() => {
      if (active.value) refresh()
    }, 500)
    setInterval(() => {
      if (playing.value) readPosition()
    }, 200)
  }
  if (window.pywebview?.api) ready()
  else window.addEventListener('pywebviewready', ready, { once: true })
})
</script>

<template>
  <aside>
    <div class="brand">
      <i><AudioLines :size="22" /></i>MusicAgent
    </div>
    <button class="new" @click="open(fresh())"><Plus />新建会话</button>
    <small>最近会话</small>
    <nav>
      <button v-if="!current" class="chosen"><MessageSquare />新会话</button>
      <button
        v-for="s in info?.sessions"
        :key="s.id"
        :class="{ chosen: s.id === session }"
        @click="open(s.id)"
      >
        <MessageSquare /><span>{{ s.title }}</span
        ><LoaderCircle class="spin" v-if="active === s.id" />
      </button>
    </nav>
    <footer>
      <button @click="panel = '插件管理'"><Blocks />插件管理</button>
      <button @click="configure"><Settings2 />模型配置</button>
    </footer>
  </aside>
  <main :class="{ empty: !tasks.length }">
    <header>
      <span>{{ current?.title || '新会话' }}</span>
      <button @click="configure">
        <b :class="{ ok: info?.configured }"></b>{{ info?.model || '连接中' }}
      </button>
    </header>
    <section v-if="!tasks.length" class="landing">
      <div class="wave" aria-hidden="true">
        <svg viewBox="0 0 640 128" fill="none">
          <defs>
            <linearGradient id="ink">
              <stop stop-color="#95baff" stop-opacity="0" />
              <stop offset=".32" stop-color="#5686fa" />
              <stop offset=".63" stop-color="#8454ef" />
              <stop offset="1" stop-color="#e997da" stop-opacity="0" />
            </linearGradient>
          </defs>
          <path
            v-for="n in 27"
            :key="n"
            :d="`M0 64 Q80 ${28 + n * 3} 156 64 T274 ${20 + n * 3} C330 ${-60 + n * 6} 342 ${182 - n * 6} 409 ${76 - n} S525 ${38 + n * 2} 640 64`"
            stroke="url(#ink)"
            stroke-width="1.25"
            opacity=".65"
          />
        </svg>
      </div>
      <h1>今天想怎么处理音频？</h1>
    </section>
    <section v-else class="timeline" ref="scroll">
      <article v-for="t in tasks" :key="t.id">
        <div class="question">{{ t.prompt }}</div>
        <div class="sources">
          <button
            v-for="a in sources(t)"
            @click="a.type === 'audio' ? play(a.id) : reuse(a)"
          >
            <component
              :is="a.type !== 'audio' ? Plus : playing === a.id ? Square : Play"
            />{{ a.name }}
          </button>
        </div>
        <template v-for="a in sources(t)">
          <SeekBar
            class="source-seek"
            v-if="playing === a.id"
            :duration="a.metadata.duration_seconds"
            :position="playing === a.id ? position : 0"
            @seek="play(a.id, $event)"
          />
        </template>
        <div class="answer">
          <i><AudioLines /></i>
          <div class="response">
            <strong>MusicAgent</strong>
            <div
              class="progress"
              v-if="
                ['排队中', '规划中', '重新规划', '执行中', '等待授权'].includes(
                  t.status,
                )
              "
            >
              <LoaderCircle class="spin" />{{
                cancelling ? '正在取消' : t.status
              }}
              {{ t.plan.join(' → ') }}
            </div>
            <p v-else>{{ t.reply || t.status }}</p>
            <details v-if="t.logs.length">
              <summary>{{ t.status }} · {{ t.logs.length }} 个步骤</summary>
              <div v-for="l in t.logs" class="step">
                <component :is="l.state === '完成' ? Check : CircleAlert" />{{
                  l.title
                }}
                · {{ l.message || l.state }}
                <span v-if="Object.keys(l.params).length">{{
                  Object.entries(l.params)
                    .map(([k, v]) => k + '=' + v)
                    .join(' ')
                }}</span>
              </div>
              <small>任务 {{ t.id }}</small>
            </details>
            <div
              class="other-result"
              v-for="a in t.files.filter((x) => x.type !== 'audio')"
              :key="a.id"
            >
              <details>
                <summary>{{ a.name }}</summary>
                <pre>{{
                  typeof a.content === 'string'
                    ? a.content
                    : JSON.stringify(a.content, null, 2)
                }}</pre>
              </details>
              <button title="作为下一次输入" @click="reuse(a)"><Plus /></button>
              <button
                v-if="a.file_id"
                title="另存为"
                @click="
                  async () => notify(await bridge().export(session, a.id))
                "
              >
                <Download />
              </button>
            </div>
            <div v-for="a in outputs(t).slice(-1)" class="output">
              <button class="listen" @click="play(a.id)" title="试听或停止">
                <component
                  :is="playing === a.id ? Square : Play"
                  fill="currentColor"
                />
              </button>
              <div>
                <span>{{ a.name }}</span><small
                  >{{ a.format.toUpperCase() }} ·
                  {{ a.metadata.sample_rate_hz }} Hz</small
                >
                <SeekBar
                  :duration="a.metadata.duration_seconds"
                  :position="playing === a.id ? position : 0"
                  @seek="play(a.id, $event)"
                />
              </div>
              <button title="作为下一次输入" @click="reuse(a)"><Plus /></button>
              <button
                title="另存为"
                @click="
                  async () => notify(await bridge().export(session, a.id))
                "
              >
                <Download />
              </button>
            </div>
            <details v-if="outputs(t).length > 1">
              <summary>中间文件</summary>
              <template v-for="a in outputs(t).slice(0, -1)" :key="a.id"
                ><div class="step">
                  <button @click="play(a.id)">
                    <component :is="playing === a.id ? Square : Play" />{{
                      a.name
                    }}</button
                  ><button @click="reuse(a)"><Plus /></button
                  ><button
                    title="另存为"
                    @click="
                      async () => notify(await bridge().export(session, a.id))
                    "
                  >
                    <Download />
                  </button>
                </div>
                <SeekBar
                  v-if="playing === a.id"
                  :duration="a.metadata.duration_seconds"
                  :position="playing === a.id ? position : 0"
                  @seek="play(a.id, $event)"
                />
              </template>
            </details>
          </div>
        </div>
      </article>
    </section>
    <div class="compose">
      <div class="box">
        <div class="chips" v-if="selected.length">
          <button
            v-for="a in selected"
            :key="a.id"
            @click="remove(a)"
            title="移除"
          >
            <FileAudio2 /><span>{{ a.name }}</span
            ><X />
          </button>
        </div>
        <textarea
          ref="editor"
          maxlength="2000"
          v-model="prompt"
          placeholder="描述你的想法，或添加一段音频…"
          @keydown.enter.exact="
            (e) => {
              if (!e.isComposing) {
                e.preventDefault()
                send()
              }
            }
          "
        ></textarea>
        <div class="actions">
          <button @click="choose" :disabled="sending">
            <Paperclip />{{ info?.extendedImports ? '添加素材' : '添加音频' }}
          </button>
          <button
            class="send"
            v-if="active"
            @click="
              cancelling = true;
              bridge().cancel()
            "
            title="取消当前任务"
          >
            <Square fill="currentColor" />
          </button>
          <button
            class="send"
            v-else
            @click="send"
            :disabled="!prompt.trim() || busy || !info"
            title="发送"
          >
            <ArrowUp />
          </button>
        </div>
      </div>
      <div v-if="!tasks.length" class="examples">
        <button
          v-for="e in examples"
          @click="
            prompt = e.text;
            editor?.focus()
          "
        >
          <component :is="e.icon" />{{ e.title }}<ArrowUpRight />
        </button>
      </div>
      <small v-if="!tasks.length" class="privacy"
        >对话与音频属性将发送至模型服务，可能产生费用。音频留在本机。</small
      >
    </div>
    <div class="toast" v-if="notice">{{ notice }}</div>
  </main>
  <div
    v-if="panel"
    class="shade"
    @click.self="closePanel"
    @keydown.esc="closePanel"
  >
    <section class="dialog">
      <div class="row">
        <h2>{{ editing?.plugin.name ?? panel }}</h2>
        <button @click="closePanel" :disabled="saving" aria-label="关闭">
          <X />
        </button>
      </div>
      <PluginSettings
        v-if="editing"
        :plugin="editing.plugin.id"
        :page="editing.page"
        @close="editing = undefined"
        @saved="saved"
      />
      <template v-else-if="panel === '插件管理'">
        <div class="row">
          <label for="player-chooser">默认播放器</label>
          <select
            id="player-chooser"
            :value="info?.player"
            @change="selectPlayer"
          >
            <option
              v-for="player in info?.plugins.filter((p) =>
                info?.players.includes(p.id),
              )"
              :value="player.id"
            >
              {{ player.name }}
            </option>
          </select>
        </div>
        <div v-for="p in info?.plugins" class="plugin">
          <div class="row">
            <strong
              >{{ p.name }} <small>v{{ p.version }}</small></strong
            >
            <div class="plugin-actions">
              <button
                v-if="p.configurable && p.enabled && !p.error"
                :data-plugin="p.id"
                @click="settings(p)"
              >
                设置
              </button>
              <button
                v-if="p.id !== 'player'"
                :aria-label="p.name"
                role="switch"
                :aria-checked="info?.settings[p.id] ?? p.enabled"
                @click="toggle(p)"
              >
                <em />
              </button>
            </div>
          </div>
          <p>
            {{
              p.error ||
              (p.enabled
                ? p.player
                  ? p.id === info?.player
                    ? '使用中'
                    : '可选播放器'
                  : p.tools.join(' · ')
                : '未启用')
            }}{{ p.network ? ' · 联网' : '' }}{{ p.paid ? ' · 付费' : '' }}
          </p>
          <p v-if="(info?.settings[p.id] ?? p.enabled) !== p.enabled">
            重启后生效
          </p>
        </div>
        <p>插件与应用共享本机权限，请仅启用可信插件。</p>
      </template>
      <form v-else-if="info" class="key-form" @submit.prevent="saveModel">
        <label for="llm-base">服务地址（Base URL）</label>
        <div class="key-field">
          <input
            id="llm-base"
            v-model="address"
            :disabled="saving"
            required
            placeholder="https://api.example.com/v1"
            autocomplete="off"
            spellcheck="false"
          />
        </div>
        <label for="llm-model">模型名称</label>
        <div class="key-field">
          <input
            id="llm-model"
            v-model="modelName"
            :disabled="saving"
            required
            placeholder="服务商提供的模型 ID"
            autocomplete="off"
            spellcheck="false"
          />
        </div>
        <div class="row">
          <label for="api-key">API Key</label>
          <small>{{
            sameService ? info.keySource : '请填写新服务的密钥'
          }}</small>
        </div>
        <div class="key-field">
          <input
            id="api-key"
            ref="keyInput"
            v-model="apiKey"
            :type="reveal ? 'text' : 'password'"
            autocomplete="off"
            autocapitalize="none"
            autocorrect="off"
            spellcheck="false"
            :disabled="saving"
            :placeholder="canReuse ? '留空沿用当前密钥' : '粘贴 API Key'"
          />
          <button
            type="button"
            :aria-label="reveal ? '隐藏密钥' : '显示密钥'"
            @click="reveal = !reveal"
          >
            <component :is="reveal ? EyeOff : Eye" />
          </button>
        </div>
        <p v-if="keyError" class="key-error" role="alert">{{ keyError }}</p>
        <p>
          支持 OpenAI 兼容的 Chat Completions
          接口。对话、工具说明和音频属性会发送给所选服务，可能产生费用。
        </p>
        <div class="key-actions">
          <button type="button" :disabled="saving" @click="closePanel">
            取消
          </button>
          <button type="submit" :disabled="saving || !canSave">
            <LoaderCircle v-if="saving" class="spin" />
            {{
              canReuse && !apiKey && info.keySource !== 'macOS 钥匙串'
                ? '保存并将密钥存入钥匙串'
                : '保存'
            }}
          </button>
        </div>
      </form>
    </section>
  </div>
  <div v-if="approval" class="shade consent">
    <section
      class="dialog"
      role="alertdialog"
      aria-modal="true"
      aria-label="确认插件调用"
    >
      <h2>{{ approval.paid ? '确认付费调用' : '确认联网调用' }}</h2>
      <p>{{ approval.plugin }} · {{ approval.tool }}</p>
      <strong>{{ approval.provider }} · 1 次</strong>
      <p v-for="url in approval.endpoints">{{ url }}</p>
      <p>预计费用 · {{ approval.cost }}</p>
      <p>
        {{ approval.network ? '将发送以下输入和参数' : '将处理以下输入和参数' }}
      </p>
      <p v-for="a in approval.inputs">
        {{ a.name }} · {{ a.type }} · {{ a.id }}
      </p>
      <pre>{{
        JSON.stringify(
          { 参数: approval.params, 设置: approval.options },
          null,
          2,
        )
      }}</pre>
      <div class="key-actions">
        <button @click="decide(false)">拒绝</button
        ><button type="submit" @click="decide(true)">仅允许本次</button>
      </div>
    </section>
  </div>
</template>
