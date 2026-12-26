<script setup lang="ts">
import { ref } from 'vue'
import { ArrowRight, UserRound, LockKeyhole, Eye, EyeOff } from '@lucide/vue'
import { request, errorText } from './api'
import type { Session } from './model'

const props = defineProps<{ demo: boolean }>()
const emit = defineEmits<{ loggedIn: [session: Session] }>()
const username = ref(props.demo ? 'demo' : '')
const password = ref(props.demo ? 'demo-12345678' : '')
const error = ref('')
const busy = ref(false)
const visible = ref(false)

async function submit() {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    const session = await request<Session>('login', 'POST', { username: username.value.trim(), password: password.value })
    emit('loggedIn', session)
  } catch (e) {
    error.value = errorText(e)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <main class="login">
    <form class="panel login-form" @submit.prevent="submit">
      <img src="/icon.svg" width="52" height="52" alt="">
      <h1>LOL 黑名单助手</h1>
      <p class="muted">{{ demo ? '本地演示 · 使用模拟对局数据' : '登录你的个人助手' }}</p>
      <label for="user">账号</label>
      <div class="field-icon">
        <UserRound />
        <input id="user" v-model="username" placeholder="输入账号" autocomplete="username" autocapitalize="off" required>
      </div>
      <label for="password">密码</label>
      <div class="field-icon">
        <LockKeyhole />
        <input id="password" v-model="password" :type="visible ? 'text' : 'password'" autocomplete="current-password" placeholder="输入密码" required>
        <button type="button" class="icon" :aria-label="visible ? '隐藏密码' : '显示密码'" @click="visible = !visible">
          <EyeOff v-if="visible" /><Eye v-else />
        </button>
      </div>
      <p v-if="error" role="alert">{{ error }}</p>
      <button class="primary" :disabled="busy">{{ busy ? '登录中…' : '登录' }}<ArrowRight /></button>
    </form>
  </main>
</template>
