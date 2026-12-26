<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, shallowRef, watch } from 'vue'
import {
  Swords, History, ShieldBan, Settings2, LogOut, RefreshCw,
  CircleCheck, ChevronDown, FlaskConical, Monitor, X,
} from '@lucide/vue'
import { request, errorText } from './api'
import { formatDate, type Editor, type Entry, type Game, type Live, type Session, type Settings, type TagUpdate } from './model'
import Login from './Login.vue'
import LiveView from './LiveView.vue'
import HistoryView from './HistoryView.vue'
import Blacklist from './Blacklist.vue'
import Preferences from './Preferences.vue'
import EntryDialog from './EntryDialog.vue'

const pages = [
  { key: 'live', title: '本局', icon: Swords },
  { key: 'history', title: '对局历史', icon: History },
  { key: 'blacklist', title: '黑名单', icon: ShieldBan },
  { key: 'settings', title: '设置', icon: Settings2 },
] as const
const scenarios = [
  ['ChampSelect', '选人'], ['InProgress', '对局中'], ['EndOfGame', '结算'],
  ['Lobby', '大厅'], ['Offline', '电脑离线'],
]
const session = ref<Session>()
const live = shallowRef<Live>()
const settings = shallowRef<Settings>()
const games = shallowRef<Game[]>([])
const entries = shallowRef<Entry[]>([])
const editor = ref<Editor>()
const page = ref(pages[0] as typeof pages[number])
const selectedGame = ref<number>()
const error = ref('')
const busy = ref(false)
const notice = ref('')
const streamDown = ref(false)
const loggedIn = computed(() => session.value?.authenticated)
let stream: EventSource | undefined
let noticeTimeout: number, poll: number

function inform(text: string) {
  notice.value = text
  window.clearTimeout(noticeTimeout)
  noticeTimeout = window.setTimeout(() => { notice.value = '' }, 3200)
}

function navigate() {
  page.value = pages.find(p => p.key === location.hash.slice(1)) ?? pages[0]
  if (page.value.key !== 'history') selectedGame.value = undefined
  window.scrollTo({ top: 0 })
}

function openHistory(no?: number) {
  selectedGame.value = no
  location.hash = 'history'
}

function clearSession() {
  stream?.close()
  stream = undefined
  epoch++
  session.value = { authenticated: false, username: '', demo: !!session.value?.demo }
  editor.value = undefined
  live.value = undefined
  settings.value = undefined
  entries.value = []
  games.value = []
  notice.value = error.value = ''
  streamDown.value = false
}

async function logout() {
  try {
    await request('logout', 'POST', {})
    clearSession()
  } catch (e) { error.value = errorText(e) }
}

async function connect() {
  error.value = ''
  try {
    session.value = await request<Session>('session')
  } catch (e) { error.value = errorText(e) }
}

// SSE events signal updates. Re-read each affected resource so a reconnect never replays old games.
type Resource = 'state' | 'blacklist' | 'history' | 'settings'
const resources: Resource[] = ['state', 'blacklist', 'history', 'settings']
const pending = new Set<Resource>()
let epoch = 0
let syncing = false
async function sync(...sources: Resource[]) {
  if (!loggedIn.value) return
  for (const key of sources.length ? sources : resources) pending.add(key)
  if (syncing) return
  syncing = true
  try {
    while (pending.size && loggedIn.value) {
      const keys = [...pending]
      pending.clear()
      const auth = epoch
      // A slow request from a previous session must not populate the next session.
      const result = await Promise.allSettled(keys.map(async key => {
        if (key === 'state') {
          const data = await request<Live>('state')
          if (auth === epoch) live.value = data
        } else if (key === 'history') {
          const data = await request<{ games: Game[] }>('history')
          if (auth === epoch) games.value = data.games
        } else if (key === 'blacklist') {
          const data = await request<Entry[]>('blacklist')
          if (auth === epoch) entries.value = data
        } else {
          const data = await request<Settings>('settings')
          if (auth === epoch) settings.value = data
        }
      }))
      if (auth !== epoch) continue
      const failure = result.find(r => r.status === 'rejected')
      if (failure) error.value = errorText(failure.reason)
      else if (keys.length === resources.length) error.value = ''
    }
  } finally {
    syncing = false
  }
}

function start() {
  sync()
  stream = new EventSource('/events')
  stream.onopen = () => {
    if (streamDown.value) sync()
    streamDown.value = false
  }
  stream.onerror = () => { streamDown.value = true }
  stream.onmessage = event => {
    const { type } = JSON.parse(event.data)
    if (type === 'blacklist') sync('state', 'history', 'blacklist')
    else if (type === 'history') sync('history', 'state')
    else if (type === 'settings') sync('settings')
    else if (type === 'state') sync('state')
  }
}

function tagsUpdated(change: TagUpdate) {
  if (settings.value) settings.value = { ...settings.value, reasons: change.reasons }
  if (change.original && change.name) sync('state', 'blacklist', 'history')
}

function entryUpdated(message: string) {
  editor.value = undefined
  inform(message)
  sync('state', 'blacklist', 'history')
}

async function changeScenario(event: Event) {
  const select = event.target as HTMLSelectElement
  busy.value = true
  try {
    await request('demo/phase', 'POST', { phase: select.value })
    await sync()
  } catch (e) {
    error.value = errorText(e)
  } finally {
    select.value = ''
    busy.value = false
  }
}

function resume() {
  if (!document.hidden) sync()
}

watch(loggedIn, authenticated => { if (authenticated) start() })
watch(page, value => {
  document.title = value.title + ' · LOL 黑名单助手'
  if (value.key === 'settings') sync('settings')
})
onMounted(() => {
  navigate()
  connect()
  window.addEventListener('hashchange', navigate)
  window.addEventListener('session-expired', clearSession)
  document.addEventListener('visibilitychange', resume)
  poll = window.setInterval(() => {
    if (document.hidden || !loggedIn.value) return
    if (streamDown.value || error.value) sync()
    else if (page.value.key === 'settings') sync('state', 'settings')
    else sync('state')
  }, 15000)
})
onUnmounted(() => {
  stream?.close()
  window.clearInterval(poll)
  window.clearTimeout(noticeTimeout)
  window.removeEventListener('hashchange', navigate)
  window.removeEventListener('session-expired', clearSession)
  document.removeEventListener('visibilitychange', resume)
})
</script>

<template>
  <main v-if="!session" class="login">
    <div v-if="error" class="empty"><span role="alert">{{ error }}</span><button @click="connect">重试</button></div>
    <p v-else role="status">正在连接…</p>
  </main>
  <Login v-else-if="!session.authenticated" :demo="session.demo" @logged-in="session = $event" />
  <div v-else class="app-shell">
    <aside>
      <a href="#live" class="brand"><img src="/icon.svg" alt="" width="33" height="33">LOL 黑名单助手</a>
      <nav aria-label="主导航">
        <a v-for="item in pages" :key="item.key" :href="'#' + item.key" :aria-current="item.key === page.key ? 'page' : undefined">
          <component :is="item.icon" /><span>{{ item.title }}</span>
          <span v-if="item.key === 'blacklist'" class="nav-count">{{ entries.length }}</span>
        </a>
      </nav>
      <div class="account">
        <span class="avatar">{{ session.username.charAt(0).toUpperCase() }}</span>
        <strong>{{ session.username }}</strong>
        <button class="icon" aria-label="退出登录" title="退出登录" @click="logout"><LogOut /></button>
      </div>
    </aside>

    <main class="workspace">
      <header class="topbar">
        <h1>{{ page.title }}</h1>
        <div class="top-controls">
          <label v-if="session.demo" class="scenario">
            <FlaskConical />演示<ChevronDown />
            <select aria-label="切换演示场景" :disabled="busy" @change="changeScenario">
              <option value="" disabled selected>切换演示场景</option>
              <option v-for="[value, name] in scenarios" :key="value" :value="value">{{ name }}</option>
            </select>
          </label>
          <a v-if="live" href="#settings" class="connection" :title="live.last_seen_at ? '上次同步 ' + formatDate(live.last_seen_at) : '查看采集设备'">
            <Monitor /><i :class="{ online: live.online }"></i>{{ live.online ? '电脑在线' : '电脑离线' }}
          </a>
        </div>
      </header>
      <div v-if="error || streamDown" class="banner" role="alert">
        {{ error || '实时连接中断，正在重连。数据可能有延迟。' }}
        <button class="link" @click="sync()"><RefreshCw />刷新</button>
      </div>
      <div v-if="!live || !settings" class="empty" role="status">{{ error ? '部分数据暂时无法读取' : '正在同步…' }}</div>
      <LiveView v-else-if="page.key === 'live'" :live="live" :games="games" :paired="session.demo || settings.devices.length > 0"
        @history="openHistory" @edit="editor = { kind: 'player', player: $event }" />
      <HistoryView v-else-if="page.key === 'history'" :games="games" :open="selectedGame"
        @edit="editor = { kind: 'player', player: $event }" />
      <Blacklist v-else-if="page.key === 'blacklist'" :entries="entries" @edit="editor = $event" />
      <Preferences v-else :settings="settings" :username="session.username"
        @tags-updated="tagsUpdated" @changed="sync('settings', 'state')" @logout="logout" @notify="inform" />
    </main>
    <EntryDialog v-if="editor && settings" :editor="editor" :reasons="settings.reasons"
      @tags-updated="tagsUpdated" @cancel="editor = undefined" @saved="entryUpdated" @partial="sync('state', 'blacklist', 'history')" />
    <div v-if="notice" role="status" class="toast">
      <CircleCheck />{{ notice }}<button class="icon" aria-label="关闭提示" @click="notice = ''"><X /></button>
    </div>
  </div>
</template>
