import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'

const STATUS_LABELS = {
  queued: '排队中',
  running: '执行中',
  succeeded: '已完成',
  failed: '失败',
  canceled: '已取消',
  interrupted: '中断',
}

const STATUS_FILTERS = [
  ['', '全部状态'],
  ['running', '执行中'],
  ['failed', '失败'],
  ['succeeded', '已完成'],
]

const SOURCE_FILTERS = [
  ['', '全部来源'],
  ['web', '网页'],
  ['cli', '命令行'],
]

const KIND_LABELS = {
  create: '生成笔记',
  resummarize: '重跑总结',
  refetch: '重抓',
}

const PAGE_SIZE = 15

function timeText(iso) {
  if (!iso) return '—'
  return String(iso).slice(5, 16).replace('T', ' ')
}

function durationText(ms) {
  if (!ms && ms !== 0) return '—'
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)}s` : `${ms}ms`
}

function clip(text, size = 58) {
  const value = String(text || '').replace(/\s+/g, ' ').trim()
  return value.length > size ? `${value.slice(0, size)}…` : value
}

export default function TaskHistory({ open, onClose, onOpenNote }) {
  const [status, setStatus] = useState('')
  const [source, setSource] = useState('')
  const [page, setPage] = useState(1)
  const [data, setData] = useState({ items: [], total: 0 })
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const result = await api.taskList({ status, source, page, limit: PAGE_SIZE })
      setData(result)
      setError('')
    } catch (err) {
      setError(err.message)
    } finally {
      setLoading(false)
    }
  }, [status, source, page])

  useEffect(() => {
    if (open) load()
  }, [open, load])

  if (!open) return null

  const totalPages = Math.max(1, Math.ceil((data.total || 0) / PAGE_SIZE))

  return (
    <div className="overlay" role="dialog" aria-label="任务历史">
      <div className="sheet">
        <header className="sheet-head">
          <h2>任务历史</h2>
          <div className="inline">
            <button type="button" className="ghost" onClick={load} disabled={loading}>
              {loading ? '刷新中…' : '刷新'}
            </button>
            <button type="button" className="ghost" onClick={onClose}>关闭</button>
          </div>
        </header>

        <div className="sheet-body">
          <div className="chips">
            {STATUS_FILTERS.map(([value, label]) => (
              <button
                key={`status-${value}`}
                type="button"
                className={`chip ${status === value ? 'active' : ''}`}
                onClick={() => {
                  setStatus(value)
                  setPage(1)
                }}
              >
                {label}
              </button>
            ))}
          </div>
          <div className="chips tight">
            {SOURCE_FILTERS.map(([value, label]) => (
              <button
                key={`source-${value}`}
                type="button"
                className={`chip ghost ${source === value ? 'active' : ''}`}
                onClick={() => {
                  setSource(value)
                  setPage(1)
                }}
              >
                {label}
              </button>
            ))}
            <span className="muted small">共 {data.total} 条</span>
          </div>

          {error && <p className="error-text">{error}</p>}

          {data.items.length === 0 && !loading && (
            <p className="muted">这一组筛选下还没有任务。</p>
          )}

          <ul className="task-rows">
            {data.items.map((item) => (
              <li key={item.id} className="task-row">
                <div className="task-row-head">
                  <span className={`badge status-${item.status}`}>
                    {STATUS_LABELS[item.status] || item.status}
                  </span>
                  {item.source === 'cli' && <span className="pill">命令行</span>}
                  <span className="muted tiny">{KIND_LABELS[item.kind] || item.kind}</span>
                  <span className="muted tiny">{timeText(item.queued_at)}</span>
                  <span className="muted tiny">{durationText(item.duration_ms)}</span>
                </div>
                <p className="task-row-title">
                  {clip(item.note_title || item.share_text || item.aweme_id || item.id)}
                </p>
                <p className="muted tiny mono">
                  {item.id}
                  {item.aweme_id ? ` · aweme ${item.aweme_id}` : ''}
                  {item.category_name ? ` · ${item.category_name}` : ''}
                </p>
                {item.error_message && <p className="error-text">{item.error_message}</p>}
                <div className="task-actions">
                  {item.note_id && !item.note_deleted_at && (
                    <button
                      type="button"
                      className="link-button"
                      onClick={() => {
                        onOpenNote?.(item.note_id)
                        onClose?.()
                      }}
                    >
                      打开笔记
                    </button>
                  )}
                  {item.note_deleted_at && <span className="muted tiny">笔记已删除</span>}
                </div>
              </li>
            ))}
          </ul>

          {totalPages > 1 && (
            <div className="inline pager">
              <button
                type="button"
                className="ghost"
                disabled={page <= 1}
                onClick={() => setPage((prev) => Math.max(1, prev - 1))}
              >
                上一页
              </button>
              <span className="muted small">{page} / {totalPages}</span>
              <button
                type="button"
                className="ghost"
                disabled={page >= totalPages}
                onClick={() => setPage((prev) => Math.min(totalPages, prev + 1))}
              >
                下一页
              </button>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
