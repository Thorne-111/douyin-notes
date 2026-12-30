import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api, subscribeTask } from './api'
import SubmitCard from './components/SubmitCard'
import TaskPanel from './components/TaskPanel'
import NoteList from './components/NoteList'
import NoteDetail from './components/NoteDetail'
import SettingsPanel from './components/SettingsPanel'
import TaskHistory from './components/TaskHistory'
import './styles.css'

const EMPTY_FILTER = { q: '', categoryId: null, tag: '' }

export default function App() {
  const [health, setHealth] = useState(null)
  const [categories, setCategories] = useState([])
  const [tags, setTags] = useState([])
  const [filters, setFilters] = useState(EMPTY_FILTER)
  const [queryInput, setQueryInput] = useState('')
  const [library, setLibrary] = useState({ items: [], total: 0 })
  const [selectedId, setSelectedId] = useState(null)
  const [note, setNote] = useState(null)
  const [noteLoading, setNoteLoading] = useState(false)

  const [task, setTask] = useState(null)
  const [events, setEvents] = useState([])
  const [error, setError] = useState('')
  const [resummarizing, setResummarizing] = useState(false)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [historyOpen, setHistoryOpen] = useState(false)
  const unsubscribeRef = useRef(null)

  const refreshLibrary = useCallback(async () => {
    try {
      const data = await api.notes(filters)
      setLibrary({ items: data.items, total: data.total })
      if (data.facets) {
        setCategories(data.facets.categories || [])
        setTags(data.facets.tags || [])
      }
    } catch (err) {
      setError(err.message)
    }
  }, [filters])

  const refreshHealth = useCallback(async () => {
    try {
      setHealth(await api.health())
    } catch (err) {
      setError(err.message)
    }
  }, [])

  const refreshCategories = useCallback(async () => {
    try {
      setCategories(await api.categories())
    } catch (err) {
      setError(err.message)
    }
  }, [])

  // 提交框里「+ 新建分类…」用：建完立刻刷新下拉，返回新分类供它自动选中
  const handleCreateCategory = useCallback(
    async (name) => {
      const created = await api.createCategory({ name })
      await refreshCategories()
      refreshLibrary()
      return created
    },
    [refreshCategories, refreshLibrary],
  )

  useEffect(() => {
    refreshHealth()
    refreshLibrary()
    api.categories().then(setCategories).catch(() => {})
  }, [refreshHealth, refreshLibrary])

  useEffect(() => {
    const timer = setTimeout(() => setFilters((prev) => ({ ...prev, q: queryInput })), 300)
    return () => clearTimeout(timer)
  }, [queryInput])

  useEffect(() => {
    if (!selectedId) {
      setNote(null)
      return
    }
    let alive = true
    setNoteLoading(true)
    api
      .note(selectedId)
      .then((data) => alive && setNote(data))
      .catch((err) => alive && setError(err.message))
      .finally(() => alive && setNoteLoading(false))
    return () => {
      alive = false
    }
  }, [selectedId])

  useEffect(() => () => unsubscribeRef.current?.(), [])

  const watchTask = useCallback(
    (taskId) => {
      unsubscribeRef.current?.()
      setEvents([])
      unsubscribeRef.current = subscribeTask(taskId, {
        onEvent: (event) => {
          setEvents((prev) => [...prev, event])
          if (event.stage) {
            setTask((prev) => (prev ? { ...prev, stage: event.stage } : prev))
          }
        },
        onEnd: async (type) => {
          const final = await api.task(taskId).catch(() => null)
          if (final) setTask(final)
          if (type === 'done') {
            setSelectedId(final?.note_id || null)
            refreshLibrary()
            refreshHealth()
          }
          if (type === 'error') refreshLibrary()
        },
      })
    },
    [refreshHealth, refreshLibrary],
  )

  const handleSubmit = useCallback(
    async (shareText, categoryId) => {
      setError('')
      try {
        const created = await api.submit(shareText, categoryId)
        const detail = await api.task(created.task_id).catch(() => null)
        setTask(detail || { id: created.task_id, status: 'queued', stage: 'parse_link', aweme_id: created.aweme_id })
        watchTask(created.task_id)
        return true
      } catch (err) {
        if (err.code === 'DUPLICATE') {
          setError(`${err.message}${err.detail?.note_id ? '，已为你打开该笔记' : ''}`)
          if (err.detail?.note_id) setSelectedId(err.detail.note_id)
          return false
        }
        setError(err.message)
        return false
      }
    },
    [watchTask],
  )

  const handleSaveNote = useCallback(
    async (patch) => {
      if (!selectedId) return
      try {
        const updated = await api.updateNote(selectedId, patch)
        setNote(updated)
        refreshLibrary()
      } catch (err) {
        setError(err.message)
      }
    },
    [refreshLibrary, selectedId],
  )

  const handleResummarize = useCallback(
    async (noteId) => {
      setError('')
      setResummarizing(true)
      try {
        const created = await api.resummarize(noteId)
        const detail = await api.task(created.task_id).catch(() => null)
        setTask(detail || { id: created.task_id, status: 'queued', stage: 'summary', note_id: noteId })
        watchTask(created.task_id)
        setSelectedId(noteId)
      } catch (err) {
        setError(err.code === 'DUPLICATE' ? `${err.message}（看左侧进度）` : err.message)
      } finally {
        setResummarizing(false)
      }
    },
    [watchTask],
  )

  const handleRestore = useCallback(
    async (revNo) => {
      if (!selectedId) return
      setError('')
      try {
        const restored = await api.restoreRevision(selectedId, revNo)
        setNote(restored)
        refreshLibrary()
      } catch (err) {
        setError(err.message)
      }
    },
    [refreshLibrary, selectedId],
  )

  const handleReplayTerms = useCallback(
    async (noteId) => {
      setError('')
      try {
        const result = await api.replayTerms({ note_id: noteId })
        const fresh = await api.note(noteId)
        setNote(fresh)
        refreshLibrary()
        if (result.changed === 0) setError('文字稿已经是按当前术语表改过的，没有变化')
      } catch (err) {
        setError(err.message)
      }
    },
    [refreshLibrary],
  )

  const filterLabel = useMemo(() => {
    const parts = []
    if (filters.q) parts.push(`“${filters.q}”`)
    if (filters.categoryId) {
      const hit = categories.find((item) => item.id === filters.categoryId)
      if (hit) parts.push(hit.name)
    }
    if (filters.tag) parts.push(`#${filters.tag}`)
    return parts.join(' · ') || '全部笔记'
  }, [categories, filters])

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <span className="brand-mark">笔</span>
          <div>
            <h1>抖音 → 学习笔记</h1>
            <p>本机 localhost · 单人自用</p>
          </div>
        </div>
        <div className="health">
          <StatusDot ok={health?.ffmpeg?.ok} label="ffmpeg" />
          <StatusDot ok={health?.cookies?.ok} label={`cookies ${health?.cookies?.fields ?? 0}`} />
          <StatusDot ok={health?.asr?.ok} label="SenseVoice" />
          <StatusDot ok={health?.llm?.configured} label={health?.llm?.model || '未配置模型'} />
          <span className="queue">{health?.queue ? `队列 ${health.queue.running} 跑 / ${health.queue.queued} 等` : '—'}</span>
          <a className="ghost-link" href={api.exportAllUrl()}>
            导出全库 zip
          </a>
          <a className="ghost-link" href={api.exportAllUrl('wiki')} title="frontmatter + 去掉评论区噪声 + 规范文件名，不含 INDEX.md">
            导出 Wiki zip
          </a>
          <button type="button" className="ghost-link" onClick={() => setHistoryOpen(true)}>
            任务历史
          </button>
          <button type="button" className="ghost-link" onClick={() => setSettingsOpen(true)}>
            设置
          </button>
        </div>
      </header>

      {error && (
        <div className="banner" role="alert">
          <span>{error}</span>
          <button type="button" onClick={() => setError('')}>知道了</button>
        </div>
      )}

      <div className="layout">
        <aside className="rail">
          <SubmitCard categories={categories} onSubmit={handleSubmit} onCreateCategory={handleCreateCategory} />
          <TaskPanel task={task} events={events} onOpenNote={setSelectedId} onDismiss={() => setTask(null)} />

          <section className="panel list-panel">
            <div className="panel-head">
              <h2>笔记库</h2>
              <span className="muted">{library.total} 篇</span>
            </div>
            <input
              className="search"
              placeholder="搜索标题 / 文字稿 / 要点…"
              value={queryInput}
              onChange={(event) => setQueryInput(event.target.value)}
            />
            <div className="chips">
              <button
                type="button"
                className={`chip ${!filters.categoryId ? 'active' : ''}`}
                onClick={() => setFilters((prev) => ({ ...prev, categoryId: null }))}
              >
                全部
              </button>
              {categories.map((category) => (
                <button
                  key={category.id}
                  type="button"
                  className={`chip ${filters.categoryId === category.id ? 'active' : ''}`}
                  onClick={() => setFilters((prev) => ({ ...prev, categoryId: category.id }))}
                >
                  {category.name}
                  <em>{category.count}</em>
                </button>
              ))}
            </div>
            {tags.length > 0 && (
              <div className="chips tight">
                {tags.slice(0, 12).map((tag) => (
                  <button
                    key={tag.id}
                    type="button"
                    className={`chip ghost ${filters.tag === tag.name ? 'active' : ''}`}
                    onClick={() =>
                      setFilters((prev) => ({ ...prev, tag: prev.tag === tag.name ? '' : tag.name }))
                    }
                  >
                    #{tag.name}
                  </button>
                ))}
              </div>
            )}
            <NoteList items={library.items} selectedId={selectedId} onSelect={setSelectedId} />
          </section>
        </aside>

        <main className="main">
          <div className="main-head">
            <h2>{note ? note.title : filterLabel}</h2>
            {note?.note_version && <span className="badge">{note.note_version}</span>}
          </div>
          {noteLoading && <p className="muted">加载中…</p>}
          {!noteLoading && !note && <EmptyState />}
          {note && !noteLoading && (
            <NoteDetail
              note={note}
              categories={categories}
              onSave={handleSaveNote}
              onResummarize={handleResummarize}
              onRestore={handleRestore}
              onReplayTerms={handleReplayTerms}
              busy={resummarizing}
            />
          )}
        </main>
      </div>

      <TaskHistory
        open={historyOpen}
        onClose={() => setHistoryOpen(false)}
        onOpenNote={setSelectedId}
      />

      <SettingsPanel
        open={settingsOpen}
        onClose={() => setSettingsOpen(false)}
        onChanged={() => {
          refreshHealth()
          refreshLibrary()
        }}
      />
    </div>
  )
}

function StatusDot({ ok, label }) {
  return (
    <span className={`status ${ok ? 'ok' : 'bad'}`} title={ok ? '正常' : '异常'}>
      <i />
      {label}
    </span>
  )
}

function EmptyState() {
  return (
    <div className="empty">
      <h3>还没有打开的笔记</h3>
      <p>左侧粘贴抖音分享文本 → 提交 → 看进度 → 阅读笔记。</p>
      <ul>
        <li>六阶段流水线：解析链接 → 抓元数据 → 页面文本 → 语音转写 → AI 总结 → 落库</li>
        <li>笔记详情里可改分类、补标签、写「我的思考」，每次改动都会存一版修订，可对比、可回滚</li>
        <li>导出为单篇 Markdown，或用右上角「导出全库 zip」拿一次性快照</li>
      </ul>
    </div>
  )
}
