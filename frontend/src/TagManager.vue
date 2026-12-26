<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { Pencil, Plus } from '@lucide/vue'
import { errorText, request } from './api'
import type { TagUpdate } from './model'

const props = defineProps<{ reasons: string[] }>()
const emit = defineEmits<{ updated: [change: TagUpdate] }>()
const original = ref('')
const draft = ref('')
const field = ref<HTMLInputElement>()
const busy = ref(false)
const error = ref('')
const full = computed(() => !original.value && props.reasons.length >= 30)

async function edit(tag = '') {
  original.value = draft.value = tag
  error.value = ''
  await nextTick()
  field.value?.select()
}

function submitName(event: KeyboardEvent) {
  if (event.isComposing) return
  event.preventDefault()
  void save()
}

async function save(remove = false) {
  if (busy.value) return
  const name = remove ? '' : draft.value.trim()
  if (!remove && (!name || name === original.value || full.value)) return
  if (name && props.reasons.includes(name)) {
    error.value = '已有同名标签'
    return
  }
  busy.value = true
  error.value = ''
  try {
    const { reasons } = await request<{ reasons: string[] }>('settings/tags', 'PATCH', {
      original: original.value || null, name: name || null,
    })
    emit('updated', { original: original.value, name, reasons })
    original.value = draft.value = ''
  } catch (e) {
    error.value = errorText(e)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="tag-manager">
    <div class="chips">
      <button v-for="tag in reasons" :key="tag" type="button" :aria-label="'修改标签 ' + tag"
        :aria-pressed="original === tag" :disabled="busy" @click="edit(tag)">
        {{ tag }}<Pencil />
      </button>
    </div>
    <div class="split">
      <input ref="field" v-model="draft" :disabled="busy || full" maxlength="60"
        :aria-label="original ? '修改标签名称' : '新增标签'" :placeholder="full ? '已满 30 个标签' : '输入标签名称'"
        @keydown.enter="submitName" @input="error = ''">
      <button type="button" :disabled="busy || full || !draft.trim() || draft.trim() === original" @click="save()">
        <Plus v-if="!original" />{{ original ? '保存改名' : '添加标签' }}
      </button>
    </div>
    <template v-if="original">
      <small>改名会同步更新已使用此标签的玩家。移除只影响可选列表。</small>
      <div class="split">
        <button type="button" class="link remove-tag" :disabled="busy" @click="save(true)">移除预设</button>
        <button type="button" class="link" :disabled="busy" @click="edit()">取消修改</button>
      </div>
    </template>
    <p v-if="error" role="alert">{{ error }}</p>
  </div>
</template>
