<script setup lang="ts">
import { computed } from 'vue'
import { ChevronRight, ShieldBan } from '@lucide/vue'
import { formatDate, modeTitle, outcome, type Game } from './model'
const props = defineProps<{ game: Game }>()
const mine = computed(() => props.game.players.find(p => p.is_me))
const hits = computed(() => props.game.players.filter(p => p.blacklist_id).length)
</script>

<template>
  <button class="game-summary">
    <span class="result" :class="{ won: game.my_win, lost: game.my_win === false }">{{ outcome(game.my_win) }}</span>
    <span class="copy">
      <strong>{{ modeTitle(game.mode) }}</strong>
      <small>{{ formatDate(game.ts) }}</small>
    </span>
    <span v-if="mine" class="score">
      <strong>{{ mine.champion }}</strong>
      <small>{{ mine.kda }}</small>
    </span>
    <span v-if="hits" class="reason" :aria-label="'已拉黑 ' + hits + ' 人'"><ShieldBan /> {{ hits }}</span>
    <ChevronRight class="chevron" />
  </button>
</template>
