<script setup lang="ts">
import TagList from './TagList.vue'
import { computed, ref, watch } from 'vue'
import { ArrowDownWideNarrow, Plus, Search, Pencil, Trash2 } from '@lucide/vue'
import { entryName, formatDate, type Editor, type Entry } from './model'

const props = defineProps<{ entries: Entry[] }>()
const emit = defineEmits<{ edit: [editor: Editor] }>()
const keyword = ref('')
const byHits = ref(false)
const limit = ref(50)
const filtered = computed(() => {
  const q = keyword.value.trim().toLowerCase()
  const result = props.entries.filter(r => !q || [entryName(r), ...r.tags, r.notes, r.puuid, r.summoner_id].some(
    v => v && String(v).toLowerCase().includes(q)))
  return byHits.value ? result.sort((a, b) => b.hit_count - a.hit_count || b.id - a.id) : result
})
watch([keyword, byHits], () => { limit.value = 50 })
function edit(entry: Entry, kind: 'remove' | 'player') {
  emit('edit', { kind, player: { name: entryName(entry), tags: entry.tags, notes: entry.notes, blacklist_id: entry.id } })
}
</script>

<template>
  <div class="tools">
    <div class="field-icon"><Search /><input v-model="keyword" type="search" placeholder="搜索玩家、ID、标签或备注" aria-label="搜索玩家、ID、标签或备注"></div>
    <button class="sort" :aria-pressed="byHits" @click="byHits = !byHits"><ArrowDownWideNarrow />{{ byHits ? '按命中' : '按添加时间' }}</button>
    <button class="primary" @click="$emit('edit', { kind: 'bulk' })"><Plus />添加玩家</button>
  </div>
  <section class="panel entries">
    <div class="entry-head"><span>玩家 · {{ filtered.length }}</span><span>标签和备注</span><span>命中次数</span><span>最近命中</span><span>操作</span></div>
    <article v-for="entry in filtered.slice(0, limit)" :key="entry.id" class="entry">
      <strong>{{ entryName(entry) }}</strong>
      <span class="note"><TagList :tags="entry.tags" />{{ entry.notes || (entry.tags.length ? '' : '未填写备注') }}</span>
      <span class="hits" :class="{ highlighted: entry.hit_count > 0 }"><span>命中 </span>{{ entry.hit_count }} 次</span>
      <small><span>最近命中 </span>{{ entry.last_seen_at ? formatDate(entry.last_seen_at) : '—' }}</small>
      <div class="actions">
        <button class="icon" title="编辑标签和备注" :aria-label="'编辑标签和备注 ' + entryName(entry)" @click="edit(entry, 'player')"><Pencil /></button>
        <button class="icon remove" title="移出黑名单" :aria-label="'移出黑名单 ' + entryName(entry)" @click="edit(entry, 'remove')"><Trash2 /></button>
      </div>
    </article>
    <p v-if="!filtered.length" class="empty">{{ keyword ? '没有匹配的玩家' : '黑名单为空，可手动添加或从历史对局中拉黑玩家。' }}</p>
  </section>
  <button v-if="filtered.length > limit" class="load" @click="limit += 50">加载更多</button>
</template>
