import assert from 'node:assert/strict'
import test from 'node:test'
import { decodeText, entryName, formatDate, gameStage, rosterStatus } from '../src/model.ts'
import { request } from '../src/api.ts'

const live = { online: true, connected: true, phase: 'ChampSelect', last_game: { no: 11 } }
test('离线和未检测到客户端时，不保留旧的选人提示', () => {
  assert.equal(gameStage(live), 'pick')
  assert.equal(gameStage({ ...live, online: false }), 'offline')
  assert.equal(gameStage({ ...live, connected: false }), 'idle')
  assert.equal(gameStage({ ...live, phase: 'InProgress' }), 'playing')
})

test('等待结算时不显示上一场名单', () => {
  assert.equal(gameStage({ ...live, phase: 'WaitingForStats' }), 'fetching')
  assert.equal(gameStage({ ...live, phase: 'EndOfGame', last_game: null }), 'fetching')
  assert.equal(gameStage({ ...live, phase: 'EndOfGame' }), 'end')
})

test('区分未命中、身份缺失和正在读取', () => {
  assert.equal(rosterStatus([]).title, '正在读取队友名单')
  assert.equal(rosterStatus([{ state: 'safe' }]).title, '未命中黑名单')
  assert.equal(rosterStatus([{ state: 'unknown' }]).title, '1 名队友身份待确认')
  assert.deepEqual(rosterStatus([{ state: 'hit' }, { state: 'safe' }, { state: 'unknown' }]), {
    checked: 2, hits: 1, title: '1 名队友在黑名单中',
  })
})

test('标签、纯 PUUID、数字 ID 及缺失日期', () => {
  assert.equal(entryName({ display_name: '木木', tagline: '0101' }), '木木#0101')
  assert.equal(entryName({ puuid: 'only-puuid' }), 'only-puuid')
  assert.equal(entryName({ summoner_id: 1234567 }), '1234567')
  assert.equal(formatDate(null), '暂无记录')
})

test('兼容 UTF-8 BOM 和 Windows GBK 名单', () => {
  assert.equal(decodeText(new TextEncoder().encode('\ufeff测试').buffer), '测试')
  assert.equal(decodeText(new Uint8Array([0xb2, 0xe2, 0xca, 0xd4]).buffer), '测试')
})

test('所有写请求把对象编码为 JSON，读取不含请求体', async t => {
  const fetch = t.mock.method(globalThis, 'fetch', async () => Response.json({ ok: true }))
  for (const method of ['POST', 'PATCH', 'PUT']) {
    const body = { notes: '备注 ' + method }
    await request('blacklist', method, body)
    const [path, init] = fetch.mock.calls.at(-1).arguments
    assert.equal(path, '/api/blacklist')
    assert.equal(init.method, method)
    assert.equal(init.headers['Content-Type'], 'application/json')
    assert.deepEqual(JSON.parse(init.body), body)
  }
  await request('state')
  assert.equal(fetch.mock.calls.at(-1).arguments[1].body, undefined)
  assert.equal(fetch.mock.calls.at(-1).arguments[1].cache, 'no-store')
})
