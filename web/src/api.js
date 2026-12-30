const BASE = ''

async function request(path, options = {}) {
  const response = await fetch(`${BASE}${path}`, {
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
    ...options,
  })
  const text = await response.text()
  let body = null
  try {
    body = text ? JSON.parse(text) : null
  } catch {
    throw new Error(`响应不是 JSON：${text.slice(0, 120)}`)
  }
  if (!body || body.ok !== true) {
    const error = body?.error || { code: 'unknown', message: '请求失败' }
    const wrapped = new Error(error.message || '请求失败')
    wrapped.code = error.code
    wrapped.detail = error.detail || {}
    throw wrapped
  }
  return body.data
}

export const api = {
  health: () => request('/api/health'),
  categories: () => request('/api/categories'),
  createCategory: (payload) =>
    request('/api/categories', { method: 'POST', body: JSON.stringify(payload) }),
  patchCategory: (id, payload) =>
    request(`/api/categories/${id}`, { method: 'PATCH', body: JSON.stringify(payload) }),
  deleteCategory: (id) => request(`/api/categories/${id}`, { method: 'DELETE' }),
  tags: () => request('/api/tags'),
  submit: (shareText, categoryId) =>
    request('/api/tasks', {
      method: 'POST',
      body: JSON.stringify({ share_text: shareText, category_id: categoryId ?? null }),
    }),
  task: (taskId) => request(`/api/tasks/${encodeURIComponent(taskId)}`),
  taskList: ({ status = '', source = '', kind = '', page = 1, limit = 15 } = {}) => {
    const params = new URLSearchParams({ page: String(page), limit: String(limit) })
    if (status) params.set('status', status)
    if (source) params.set('source', source)
    if (kind) params.set('kind', kind)
    return request(`/api/tasks?${params.toString()}`)
  },
  notes: ({ q = '', categoryId = null, tag = '', page = 1, limit = 20 } = {}) => {
    const params = new URLSearchParams({ page: String(page), limit: String(limit) })
    if (q) params.set('q', q)
    if (categoryId) params.set('category_id', String(categoryId))
    if (tag) params.set('tag', tag)
    return request(`/api/notes?${params.toString()}`)
  },
  note: (noteId) => request(`/api/notes/${encodeURIComponent(noteId)}`),
  updateNote: (noteId, patch) =>
    request(`/api/notes/${encodeURIComponent(noteId)}`, {
      method: 'PATCH',
      body: JSON.stringify(patch),
    }),
  resummarize: (noteId) =>
    request(`/api/notes/${encodeURIComponent(noteId)}/resummarize`, { method: 'POST' }),
  revisions: (noteId) => request(`/api/notes/${encodeURIComponent(noteId)}/revisions`),
  revision: (noteId, revNo) =>
    request(`/api/notes/${encodeURIComponent(noteId)}/revisions/${revNo}`),
  restoreRevision: (noteId, revNo) =>
    request(`/api/notes/${encodeURIComponent(noteId)}/revisions/${revNo}/restore`, { method: 'POST' }),
  exportUrl: (noteId, flavor = '') =>
    `/api/notes/${encodeURIComponent(noteId)}/export.md${flavor ? `?flavor=${flavor}` : ''}`,
  exportAllUrl: (flavor = '') => `/api/export.zip${flavor ? `?flavor=${flavor}` : ''}`,
  settings: () => request('/api/settings'),
  patchSettings: (payload) =>
    request('/api/settings', { method: 'PATCH', body: JSON.stringify(payload) }),
  llmProfiles: () => request('/api/llm-profiles'),
  createProfile: (payload) =>
    request('/api/llm-profiles', { method: 'POST', body: JSON.stringify(payload) }),
  patchProfile: (id, payload) =>
    request(`/api/llm-profiles/${id}`, { method: 'PATCH', body: JSON.stringify(payload) }),
  activateProfile: (id) => request(`/api/llm-profiles/${id}/activate`, { method: 'POST' }),
  testProfile: (id) => request(`/api/llm-profiles/${id}/test`, { method: 'POST' }),
  deleteProfile: (id) => request(`/api/llm-profiles/${id}`, { method: 'DELETE' }),
  tagList: (q = '') => request(`/api/tags${q ? `?q=${encodeURIComponent(q)}` : ''}`),
  renameTag: (id, name) =>
    request(`/api/tags/${id}`, { method: 'PATCH', body: JSON.stringify({ name }) }),
  deleteTag: (id) => request(`/api/tags/${id}`, { method: 'DELETE' }),
  terms: () => request('/api/terms'),
  createTerm: (payload) => request('/api/terms', { method: 'POST', body: JSON.stringify(payload) }),
  patchTerm: (id, payload) =>
    request(`/api/terms/${id}`, { method: 'PATCH', body: JSON.stringify(payload) }),
  deleteTerm: (id) => request(`/api/terms/${id}`, { method: 'DELETE' }),
  previewTerms: (text) =>
    request('/api/terms/preview', { method: 'POST', body: JSON.stringify({ text }) }),
  replayTerms: (payload = {}) =>
    request('/api/terms/replay', { method: 'POST', body: JSON.stringify(payload) }),
}

export function subscribeTask(taskId, { onEvent, onEnd }) {
  const source = new EventSource(`/api/tasks/${encodeURIComponent(taskId)}/events`)
  const handle = (type) => (event) => {
    const payload = JSON.parse(event.data || '{}')
    onEvent?.({ type, ...payload })
    if (type === 'done' || type === 'error') {
      source.close()
      onEnd?.(type)
    }
  }
  const types = ['stage', 'progress', 'log', 'done', 'error', 'warn', 'heartbeat']
  types.forEach((type) => source.addEventListener(type, handle(type)))
  source.onerror = () => {
    source.close()
    onEnd?.('disconnected')
  }
  return () => source.close()
}
