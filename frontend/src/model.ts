export type Session = { authenticated: boolean; username: string; demo: boolean }
export type Device = { id: number; name: string; last_seen_at: string | null; online: boolean }
export type Settings = { devices: Device[]; reasons: string[] }
export type TagUpdate = { original: string; name: string; reasons: string[] }
interface Identity { puuid?: string | null; summoner_id?: number | null }

export interface Entry extends Identity {
  id: number
  display_name: string | null
  tagline: string | null
  tags: string[]
  notes: string
  created_at: string
  last_seen_at: string | null
  hit_count: number
}

export interface Player extends Identity {
  name: string
  tags: string[]
  notes: string
  blacklist_id: number | null
}
export interface Mate extends Player {
  state: 'unknown' | 'hit' | 'safe'
  hit_count: number
  position: string
}
export interface Participant extends Player {
  champion: string
  is_me: boolean
  is_me_team: boolean
  kda: string
  meet?: number
}
export interface Game {
  no: number
  ts: string
  game_id: number | string | null
  mode: string | null
  my_win: boolean | null
  players: Participant[]
}
export interface Live {
  online: boolean
  connected: boolean
  phase: string | null
  me: string
  last_seen_at: string | null
  teammates: Mate[]
  last_game: Game | null
}
export type Editor = { kind: 'bulk' } | { kind: 'player'; player: Player } | { kind: 'remove'; player: Player }

const MODE: Record<string, string> = { CLASSIC: '召唤师峡谷', ARAM: '极地大乱斗', PRACTICETOOL: '训练模式', CUSTOM: '自定义' }
export const modeTitle = (value: string | null) => value ? MODE[value] || value : '对局'
export const outcome = (win: boolean | null) => win == null ? '未结算' : win ? '胜利' : '失败'

export function formatDate(iso?: string | null) {
  if (!iso) return '暂无记录'
  const date = new Date(iso)
  if (!Number.isFinite(date.getTime())) return '暂无记录'
  return date.toLocaleString('zh-CN', {
    year: date.getFullYear() !== new Date().getFullYear() ? 'numeric' : undefined,
    month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
  })
}

export function entryName(entry: Entry) {
  if (!entry.display_name) return entry.puuid || String(entry.summoner_id ?? '未知玩家')
  return entry.display_name + (entry.tagline ? '#' + entry.tagline : '')
}

export function gameStage(live: Live) {
  if (!live.online) return 'offline'
  if (!live.connected) return 'idle'
  switch (live.phase) {
    case 'ChampSelect': return 'pick'
    case 'GameStart': case 'InProgress': case 'Reconnect': return 'playing'
    case 'PreEndOfGame': case 'WaitingForStats': return 'fetching'
    case 'EndOfGame': return live.last_game ? 'end' : 'fetching'
    default: return 'lobby'
  }
}

// Unknown identities must not count as checked players, even with zero hits.
export function rosterStatus(mates: Mate[]) {
  const hits = mates.filter(m => m.state === 'hit').length
  const checked = mates.filter(m => m.state !== 'unknown').length
  let title = '正在读取队友名单'
  if (hits) title = hits + ' 名队友在黑名单中'
  else if (checked && checked === mates.length) title = '未命中黑名单'
  else if (mates.length) title = (mates.length - checked) + ' 名队友身份待确认'
  return { hits, checked, title }
}

export function decodeText(data: ArrayBuffer) {
  try {
    return new TextDecoder('utf-8', { fatal: true }).decode(data)
  } catch {
    // Old Windows Notepad exports often use GBK instead of UTF-8.
    return new TextDecoder('gb18030', { fatal: true }).decode(data)
  }
}
