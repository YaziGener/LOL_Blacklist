export async function request<T = void>(path: string, method = 'GET', body?: object): Promise<T> {
  const response = await fetch('/api/' + path, {
    method,
    credentials: 'same-origin',
    cache: 'no-store',
    headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  })
  if (response.status === 401 && path !== 'login') {
    window.dispatchEvent(new Event('session-expired'))
    throw new Error('登录已过期，请重新登录')
  }
  if (!response.ok) {
    const data = await response.json().catch(() => ({}))
    const message = typeof data.detail === 'string' ? data.detail : '请求失败，请检查输入后重试'
    throw new Error(message)
  }
  if (response.status === 204) return undefined as T
  return await response.json()
}

export function errorText(error: unknown) {
  return error instanceof Error && !(error instanceof TypeError)
    ? error.message : '无法连接服务，请检查网络后重试'
}
