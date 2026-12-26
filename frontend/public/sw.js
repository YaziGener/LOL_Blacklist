// Only serve a public fallback for navigation. Session responses, IDs and notes never enter Cache Storage.
self.addEventListener('fetch', event => {
  const { request } = event
  if (request.mode !== 'navigate' || new URL(request.url).pathname !== '/') return
  event.respondWith(fetch(request).catch(() => new Response(
    '<!doctype html><html lang="zh-CN"><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="dark"><title>LOL 黑名单助手</title><main><h2>连接已断开</h2><a href="/">重新连接黑名单助手</a></main></html>',
    { headers: { 'Content-Type': 'text/html; charset=utf-8' } }
  )))
})
