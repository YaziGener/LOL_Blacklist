<script setup lang="ts">
import TagList from './TagList.vue'
import { computed, ref } from 'vue'
import { ShieldBan } from '@lucide/vue'
import type { Participant, Player } from './model'

const props = defineProps<{ players: Participant[] }>()
defineEmits<{ edit: [player: Player] }>()
const teams = computed(() => [
  { label: '我方', side: 'allies', members: props.players.filter(p => p.is_me_team) },
  { label: '对方', side: 'enemies', members: props.players.filter(p => !p.is_me_team) },
].filter(t => t.members.length))
const choice = ref(0)
</script>

<template>
  <div class="teams">
    <div v-if="teams.length > 1" class="team-tabs" aria-label="队伍">
      <button v-for="(team, index) in teams" :key="team.side" :aria-pressed="index === choice"
        @click="choice = index">{{ team.label }} · {{ team.members.length }}</button>
    </div>
    <section v-for="(team, index) in teams" :key="team.side" class="panel team"
      :class="[team.side, { inactive: teams.length > 1 && index !== choice }]">
      <h2><i></i>{{ team.label }}<span>{{ team.members.length }}</span></h2>
      <article v-for="(p, i) in team.members" :key="i" class="person" :class="{ hit: p.blacklist_id }">
        <div class="copy">
          <strong>{{ p.name || '未知玩家' }}<em v-if="p.is_me">我</em></strong>
          <small>{{ p.champion }} &nbsp; {{ p.kda }}
            <span v-if="!p.is_me && (p.meet || 0) > 1"> · 相遇 {{ p.meet }} 次</span>
          </small>
          <TagList :tags="p.tags" />
          <span v-if="p.blacklist_id && (p.notes || !p.tags.length)" class="reason"><ShieldBan />{{ p.notes || '已拉黑' }}</span>
        </div>
        <button v-if="!p.is_me && (p.puuid || p.summoner_id || (p.name && !['?', '未知玩家'].includes(p.name)))"
          class="compact" :aria-label="(p.blacklist_id ? '编辑标签和备注' : '拉黑') + ' ' + p.name" @click="$emit('edit', p)">
          {{ p.blacklist_id ? '编辑' : '拉黑' }}
        </button>
      </article>
    </section>
  </div>
</template>
