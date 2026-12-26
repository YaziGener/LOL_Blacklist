<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Search } from '@lucide/vue'
import type { Game, Player } from './model'
import GameSummary from './GameSummary.vue'
import Teams from './Teams.vue'

const props = defineProps<{ games: Game[]; open?: number }>()
defineEmits<{ edit: [p: Player] }>()
const selected = ref(props.open)
const keyword = ref('')
const limit = ref(20)
const filtered = computed(() => {
  const q = keyword.value.trim().toLowerCase()
  return !q ? props.games : props.games.filter(g => g.players.some(p => p.name?.toLowerCase().includes(q)))
})
watch(keyword, () => { limit.value = 20; selected.value = undefined })
</script>

<template>
  <div class="tools">
    <div class="field-icon"><Search /><input v-model="keyword" type="search" placeholder="搜索玩家" aria-label="搜索玩家"></div>
    <span class="count">共 {{ filtered.length }} 局</span>
  </div>
  <div class="panel history">
    <p v-if="!filtered.length" class="empty">{{ keyword ? '没有匹配的对局' : '还没有已同步的对局' }}</p>
    <div v-for="game in filtered.slice(0, limit)" :key="game.no" class="match">
      <GameSummary :game="game" :aria-expanded="selected === game.no" @click="selected = selected === game.no ? undefined : game.no" />
      <Teams v-if="selected === game.no" :players="game.players" @edit="$emit('edit', $event)" />
    </div>
  </div>
  <button v-if="filtered.length > limit" class="load" @click="limit += 20">加载更多</button>
</template>
