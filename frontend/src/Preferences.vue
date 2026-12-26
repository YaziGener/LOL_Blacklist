<script setup lang="ts">
import { ref, watch, onUnmounted } from 'vue'
import { Copy, Download, KeyRound, Laptop, Plus, Tags, LogOut } from '@lucide/vue'
import { errorText, request } from './api'
import TagManager from './TagManager.vue'
import { formatDate, type Settings, type TagUpdate } from './model'

const props = defineProps<{ settings: Settings; username: string }>()
const emit = defineEmits<{ changed: []; tagsUpdated: [change: TagUpdate]; notify: [message: string]; logout: [] }>()
const pair = ref('')
const current = ref('')
const next = ref('')
const confirm = ref('')
const revoke = ref<number>()
const error = ref<{ area: string; message: string }>()
const busy = ref('')
const server = location.origin
let expires: number
watch(() => props.settings.devices.map(d => d.id).join(','), () => {
  pair.value = ''
  revoke.value = undefined
})
onUnmounted(() => window.clearTimeout(expires))

async function run(area: string, task: () => Promise<void>) {
  if (busy.value) return
  error.value = undefined
  busy.value = area
  try {
    await task()
  } catch (e) {
    error.value = { area, message: errorText(e) }
  } finally {
    busy.value = ''
  }
}

function makeCode() {
  run('devices', async () => {
    const data = await request<{ code: string; expires_in: number }>('devices/pair', 'POST', {})
    pair.value = data.code
    window.clearTimeout(expires)
    expires = window.setTimeout(() => { pair.value = '' }, data.expires_in * 1000)
  })
}

function copyCode() {
  run('devices', async () => {
    try {
      await navigator.clipboard.writeText(pair.value)
      emit('notify', '配对码已复制')
    } catch { throw new Error('请长按配对码或选中后手动复制') }
  })
}

function removeDevice(id: number) {
  run('devices', async () => {
    await request('devices/' + id, 'DELETE')
    revoke.value = undefined
    emit('changed')
    emit('notify', '已解除设备绑定')
  })
}

function password() {
  run('password', async () => {
    if (next.value !== confirm.value) throw new Error('两次输入的新密码不一致')
    await request('password', 'POST', { old_password: current.value, new_password: next.value })
    current.value = next.value = confirm.value = pair.value = ''
    emit('notify', '已修改密码，其他浏览器已退出登录')
  })
}
</script>

<template>
  <div class="preferences">
    <section class="panel">
      <h2><Laptop />采集设备</h2>
      <p v-if="!settings.devices.length" class="muted">暂未绑定游戏电脑</p>
      <div v-for="device in settings.devices" :key="device.id" class="device">
        <div class="copy">
          <strong>{{ device.name }}</strong>
          <small>{{ device.online ? '在线' : '离线' }} · {{ device.last_seen_at ? '上次同步 ' + formatDate(device.last_seen_at) : '尚未同步' }}</small>
        </div>
        <template v-if="device.id > 0">
          <template v-if="revoke === device.id">
            <button class="link" @click="revoke = undefined">取消</button>
            <button class="compact danger" :disabled="!!busy" @click="removeDevice(device.id)">确认解绑</button>
          </template>
          <button v-else class="link" @click="revoke = device.id">解绑</button>
        </template>
      </div>
      <div v-if="pair" class="pair" role="status">
        <small>在采集程序中输入服务地址和一次性配对码</small>
        <code>{{ server }}</code>
        <div class="split"><strong>{{ pair }}</strong><button class="icon" aria-label="复制配对码" @click="copyCode"><Copy /></button></div>
        <small>10 分钟内有效，重新生成后旧码失效。</small>
      </div>
      <p v-if="error?.area === 'devices'" role="alert">{{ error.message }}</p>
      <button :disabled="!!busy" @click="makeCode"><Plus />{{ pair ? '重新生成配对码' : '生成配对码' }}</button>
    </section>

    <section class="panel">
      <h2><Tags />拉黑标签</h2>
      <TagManager :reasons="settings.reasons" @updated="emit('tagsUpdated', $event)" />
    </section>

    <form class="panel" @submit.prevent="password">
      <h2><KeyRound />修改密码</h2>
      <input hidden autocomplete="username" :value="username">
      <input v-model="current" type="password" placeholder="当前密码" aria-label="当前密码" required autocomplete="current-password" maxlength="256">
      <input v-model="next" type="password" placeholder="新密码，至少 12 位" aria-label="新密码" required minlength="12" maxlength="256" autocomplete="new-password">
      <input v-model="confirm" type="password" placeholder="再次输入新密码" aria-label="再次输入新密码" required minlength="12" maxlength="256" autocomplete="new-password">
      <p v-if="error?.area === 'password'" role="alert">{{ error.message }}</p>
      <button :disabled="!!busy">保存新密码</button>
    </form>
    <section class="panel">
      <h2><Download />数据备份</h2>
      <p class="muted">备份包含黑名单和对局历史。文件中有玩家 ID 和备注，请妥善保管。</p>
      <a class="button" href="/api/export" download>导出 JSON</a>
    </section>
    <button class="mobile-logout" @click="emit('logout')"><LogOut />退出登录</button>
  </div>
</template>
