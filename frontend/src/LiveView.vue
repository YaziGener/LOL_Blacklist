<script setup lang="ts">
import TagList from './TagList.vue'
import { computed } from 'vue'
import {
  ChevronRight, History, MonitorOff, Radio, ShieldAlert, ShieldBan, ShieldCheck,
  Swords, Trophy, UserRound, UsersRound, CircleHelp,
} from '@lucide/vue'
import Teams from './Teams.vue'
import GameSummary from './GameSummary.vue'
import { formatDate, gameStage, modeTitle, outcome, rosterStatus, type Game, type Live, type Player } from './model'

const props = defineProps<{ live: Live; games: Game[]; paired: boolean }>()
defineEmits<{ history: [no?: number]; edit: [p: Player] }>()
const stage = computed(() => gameStage(props.live))
const mates = computed(() => [...props.live.teammates].sort((a,b) => Number(b.state === 'hit') - Number(a.state === 'hit')))
const status = computed(() => rosterStatus(mates.value))
const showTeam = computed(() => stage.value === 'playing' || stage.value === 'pick')
const warning = computed(() => showTeam.value && status.value.hits > 0)
const summary = computed(() => {
  const { live } = props
  switch (stage.value) {
    case 'offline': return props.paired
      ? { label: '采集程序离线', title: '暂无实时对局', note: live.last_seen_at ? '上次同步于 ' + formatDate(live.last_seen_at) : '等待电脑连接' }
      : { label: '首次使用', title: '连接游戏电脑', note: '用配对码绑定采集程序，选人时就能在这里查看队友。' }
    case 'idle': return { label: '采集程序在线', title: '等待游戏客户端', note: '在游戏电脑上启动英雄联盟客户端。' }
    case 'lobby': return {
      label: live.phase === 'Matchmaking' ? '正在匹配' : live.phase === 'ReadyCheck' ? '等待确认' : '游戏大厅',
      title: '等待进入选人', note: '进入选人后会自动检查队友。' }
    case 'fetching': return { label: '结算中', title: '正在获取本局名单', note: '结算数据同步后自动显示。' }
    case 'end': return { label: '本局结算', title: outcome(live.last_game!.my_win), note: modeTitle(live.last_game!.mode) + ' · ' + formatDate(live.last_game!.ts) }
    default: return { label: stage.value === 'playing' ? '对局中' : '选人中', title: status.value.title,
      note: mates.value.length ? '已检查 ' + status.value.checked + ' / ' + mates.value.length + ' 名队友' : '等待采集程序同步' }
  }
})
</script>

<template>
  <section class="hero" :class="{ warning }" role="status">
    <div class="radar" aria-hidden="true">
      <span></span>
      <ShieldAlert v-if="warning" />
      <Trophy v-else-if="stage === 'end'" />
      <MonitorOff v-else-if="stage === 'offline'" />
      <Swords v-else-if="showTeam" />
      <Radio v-else />
    </div>
    <div class="hero-copy">
      <div class="phase"><i></i>{{ summary.label }}<span v-if="live.connected && live.me"><UserRound />{{ live.me }}</span></div>
      <h2>{{ summary.title }}</h2>
      <p>{{ summary.note }}</p>
      <a v-if="!paired && stage === 'offline'" class="primary" href="#settings">去配对<ChevronRight /></a>
    </div>
  </section>

  <Teams v-if="stage === 'end' && live.last_game" :key="live.last_game.no" :players="live.last_game.players" @edit="$emit('edit', $event)" />
  <div v-else class="live-grid" :class="{ solo: !showTeam }">
    <section v-if="showTeam" class="panel roster">
      <h2><UsersRound />本局队友<span>{{ mates.length }}</span></h2>
      <p v-if="!mates.length" class="empty">等待队友信息</p>
      <article v-for="(p, i) in mates" :key="i" class="person" :class="{ hit: p.state === 'hit' }">
        <span class="position">{{ p.position || '未知' }}</span>
        <div class="copy">
          <strong>{{ p.name || '未知玩家' }}</strong>
          <TagList :tags="p.tags" />
          <span v-if="p.state === 'hit'" class="reason">
            <ShieldBan />{{ p.notes ? p.notes + ' · ' : '' }}命中 {{ p.hit_count }} 次
          </span>
        </div>
        <button v-if="p.blacklist_id" class="compact" :aria-label="'编辑标签和备注 ' + p.name" @click="$emit('edit', p)">编辑</button>
        <span v-else-if="p.state === 'unknown'" class="neutral"><CircleHelp />待确认</span>
        <span v-else class="safe"><ShieldCheck />未命中</span>
      </article>
    </section>
    <section class="panel recent">
      <h2><History />最近对局<button class="link" @click="$emit('history')">全部<ChevronRight /></button></h2>
      <GameSummary v-for="game in games.slice(0, 4)" :key="game.no" :game="game" @click="$emit('history', game.no)" />
      <p v-if="!games.length" class="empty">还没有已同步的对局</p>
    </section>
  </div>
</template>
