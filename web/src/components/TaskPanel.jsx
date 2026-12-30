const STAGE_LABELS = [
  ['parse_link', '解析链接'],
  ['fetch_meta', '抓取元数据'],
  ['page_text', '提取页面文本'],
  ['transcript', '语音转写'],
  ['summary', 'AI 总结'],
  ['render', '落库'],
]

const STATUS_LABELS = {
  queued: '排队中',
  running: '执行中',
  succeeded: '已完成',
  failed: '失败',
  canceled: '已取消',
  interrupted: '中断',
}

function stageIndex(stage) {
  const index = STAGE_LABELS.findIndex(([key]) => key === stage)
  return index < 0 ? 0 : index
}

export default function TaskPanel({ task, events, onOpenNote, onDismiss }) {
  if (!task) return null
  const current = stageIndex(task.stage)
  const finished = ['succeeded', 'failed', 'canceled', 'interrupted'].includes(task.status)
  const logs = events.filter((event) => event.type !== 'heartbeat').slice(-6).reverse()

  return (
    <section className={`panel task-panel ${task.status}`}>
      <div className="panel-head">
        <h2>任务进度</h2>
        <span className={`badge status-${task.status}`}>{STATUS_LABELS[task.status] || task.status}</span>
      </div>
      <p className="muted mono">{task.aweme_id || task.id}</p>

      <ol className="stages">
        {STAGE_LABELS.map(([key, label], index) => {
          const state = finished && task.status === 'succeeded'
            ? 'done'
            : index < current
              ? 'done'
              : index === current
                ? task.status === 'running' ? 'active' : 'idle'
                : 'idle'
          return (
            <li key={key} className={state}>
              <i />
              {label}
            </li>
          )
        })}
      </ol>

      {logs.length > 0 && (
        <ul className="logs">
          {logs.map((event, index) => (
            <li key={`${event.id || index}-${index}`}>
              <span className="mono">{event.ts ? String(event.ts).slice(11, 19) : '--:--:--'}</span>
              {event.message || event.type}
            </li>
          ))}
        </ul>
      )}

      {task.error_message && <p className="error-text">{task.error_message}</p>}

      <div className="task-actions">
        {task.note_id && (
          <button type="button" className="primary" onClick={() => onOpenNote(task.note_id)}>
            打开笔记
          </button>
        )}
        {finished && (
          <button type="button" className="ghost" onClick={onDismiss}>
            收起
          </button>
        )}
      </div>
    </section>
  )
}
