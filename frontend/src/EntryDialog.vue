<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { Check, Upload, X } from '@lucide/vue'
import { errorText, request } from './api'
import TagManager from './TagManager.vue'
import { decodeText, type Editor, type TagUpdate } from './model'

const props = defineProps<{ editor: Editor; reasons: string[] }>()
const emit = defineEmits<{ cancel: []; saved: [message: string]; partial: []; tagsUpdated: [change: TagUpdate] }>()
const player = props.editor.kind === 'bulk' ? undefined : props.editor.player
const name = player?.name || '未知玩家'
const removing = props.editor.kind === 'remove'
const editing = !!player?.blacklist_id
const notes = ref(player?.notes || '')
const selected = ref([...(player?.tags ?? [])])
const managing = ref(false)
// 已从预设移除的旧标签仍可在玩家记录中查看或取消。
const options = computed(() => [...new Set([...props.reasons, ...selected.value])])

function toggleTag(tag: string) {
  if (selected.value.includes(tag)) selected.value = selected.value.filter(value => value !== tag)
  else selected.value.push(tag)
}

function tagsUpdated(change: TagUpdate) {
  const { original, name } = change
  if (!original) selected.value = [...new Set([...selected.value, name])]
  else if (name) selected.value = [...new Set(selected.value.map(tag => tag === original ? name : tag))]
  else if (!player?.tags.includes(original)) selected.value = selected.value.filter(tag => tag !== original)
  emit('tagsUpdated', change)
  managing.value = false
}

const text = ref('')
const error = ref('')
const busy = ref(false)
const dialog = ref<HTMLDialogElement>()
const files = ref<HTMLInputElement>()

onMounted(() => dialog.value!.showModal())

async function readFiles(input: FileList | null | undefined) {
  if (!input?.length || busy.value) return
  busy.value = true
  error.value = ''
  try {
    const lines = [text.value]
    for (const file of [...input]) {
      if (!file.name.toLowerCase().endsWith('.txt')) throw new Error('仅支持 TXT 文件')
      if (file.size > 256000) throw new Error('文件过大，请分批导入')
      lines.push(decodeText(await file.arrayBuffer()))
      if (lines.join('\n').length > 64000) throw new Error('一次最多导入 64000 个字符，请分批导入')
    }
    text.value = lines.join('\n').trim()
  } catch (e) {
    error.value = e instanceof TypeError ? '无法识别文件编码，请使用 UTF-8 或 GBK' : errorText(e)
  } finally {
    busy.value = false
    if (files.value) files.value.value = ''
  }
}

async function save() {
  if (busy.value || managing.value) return
  const details = { notes: notes.value.trim(), tags: selected.value }
  busy.value = true
  error.value = ''
  try {
    if (!player) {
      const result = await request<{
        counts: { added: number; updated: number }; failed: { raw: string }[]
      }>('blacklist/bulk', 'POST', { text: text.value.trim(), ...details })
      const summary = '新增 ' + result.counts.added + ' 人，更新 ' + result.counts.updated + ' 人'
      // Successful rows are already committed. Leave only failed IDs in the form for correction.
      if (result.failed.length) {
        text.value = result.failed.map(item => item.raw).join('\n')
        error.value = summary + '。输入框已保留失败的 ' + result.failed.length + ' 条，请检查 ID 或备注。'
        emit('partial')
        return
      }
      emit('saved', summary)
    } else if (removing) {
      await request('blacklist/' + player.blacklist_id, 'DELETE')
      emit('saved', '已移出黑名单')
    } else if (editing) {
      await request('blacklist/' + player.blacklist_id, 'PATCH', details)
      emit('saved', '已更新标签和备注')
    } else {
      await request('blacklist', 'POST', {
        name: player.name, puuid: player.puuid, summoner_id: player.summoner_id, ...details,
      })
      emit('saved', '已加入黑名单')
    }
  } catch (e) {
    error.value = errorText(e)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <dialog ref="dialog" aria-labelledby="edit-title" @cancel.prevent="!busy && emit('cancel')">
    <form @submit.prevent="save">
      <h2 id="edit-title">{{ removing ? '移出黑名单' : !player ? '添加玩家' : editing ? '修改标签和备注' : '加入黑名单' }}
        <button class="icon" aria-label="关闭" type="button" :disabled="busy" @click="emit('cancel')"><X /></button>
      </h2>
      <p v-if="removing">确定移除「{{ name }}」？该玩家的标签、备注和命中记录也会被删除。</p>
      <template v-else>
        <strong v-if="player">{{ name }}</strong>
        <template v-else>
          <div class="split">
            <label for="identities">玩家名或 ID</label>
            <input ref="files" hidden type="file" multiple accept=".txt,text/plain" @change="readFiles(files?.files)">
            <button type="button" class="link" :disabled="busy" @click="files?.click()"><Upload />导入 TXT</button>
          </div>
          <textarea id="identities" v-model="text" autofocus required rows="4" maxlength="64000"
            placeholder="玩家名、名字#TAG、PUUID 或数字 ID&#10;多个玩家可换行或用逗号分隔"
            @dragover.prevent @drop.prevent="readFiles($event.dataTransfer?.files)"></textarea>
          <small>每批最多 500 人。已有玩家会合并标签和备注。</small>
        </template>
        <div class="split">
          <span id="tag-label">拉黑标签 <small>可多选</small></span>
          <button type="button" class="link" :disabled="busy" @click="managing = !managing">
            {{ managing ? '返回选择' : '管理标签' }}
          </button>
        </div>
        <TagManager v-if="managing" :reasons="reasons" @updated="tagsUpdated" />
        <div v-else class="chips tag-picker" role="group" aria-labelledby="tag-label">
          <button v-for="tag in options" :key="tag" type="button" :disabled="busy"
            :aria-pressed="selected.includes(tag)" @click="toggleTag(tag)">
            <Check v-if="selected.includes(tag)" aria-hidden="true" />{{ tag }}
          </button>
        </div>
        <label for="notes">备注</label>
        <textarea id="notes" v-model="notes" rows="2" maxlength="2000" placeholder="补充说明（选填）"></textarea>
      </template>
      <p v-if="error" role="alert">{{ error }}</p>
      <footer>
        <button type="button" :disabled="busy" @click="emit('cancel')">取消</button>
        <button :class="removing ? 'danger' : 'primary'" :disabled="busy || managing || (!player && !text.trim())">
          {{ busy ? '处理中…' : removing ? '确认移除' : editing ? '保存' : '确认添加' }}
        </button>
      </footer>
    </form>
  </dialog>
</template>
