import { useEffect, useState } from 'react'
import { api } from '../api'

function Section({ title, count, children, collapsible = false, defaultOpen = true }) {
  const [open, setOpen] = useState(defaultOpen)
  const head = (
    <h3 className="section-title">
      {title}
      {typeof count === 'number' && <span className="muted small"> {count} 段</span>}
    </h3>
  )
  return (
    <section className="section">
      {collapsible ? (
        <button type="button" className="section-toggle" onClick={() => setOpen((prev) => !prev)}>
          {head}
          <span className="chev">{open ? '收起' : '展开'}</span>
        </button>
      ) : (
        head
      )}
      {open && <div className="section-body">{children}</div>}
    </section>
  )
}

function countSegments(text) {
  return text ? text.split('\n').filter((line) => line.trim()).length : 0
}

export default function NoteDetail({
  note,
  categories,
  onSave,
  onResummarize,
  onRestore,
  onReplayTerms,
  busy,
}) {
  const material = note.material || {}
  const [thoughts, setThoughts] = useState(note.my_thoughts || '')
  const [tagInput, setTagInput] = useState('')
  const [dirty, setDirty] = useState(false)
  const [revisions, setRevisions] = useState([])
  const [diffRev, setDiffRev] = useState(null)
  const [diffText, setDiffText] = useState('')
  const [diffLoading, setDiffLoading] = useState(false)

  const toggleDiff = async (revNo) => {
    if (diffRev === revNo) {
      setDiffRev(null)
      setDiffText('')
      return
    }
    setDiffRev(revNo)
    setDiffLoading(true)
    try {
      const revision = await api.revision(note.id, revNo)
      setDiffText(revision.diff || '')
    } catch (err) {
      setDiffText(`对比失败：${err.message}`)
    } finally {
      setDiffLoading(false)
    }
  }

  useEffect(() => {
    setThoughts(note.my_thoughts || '')
    setTagInput((note.tags || []).join(', '))
    setDirty(false)
    setDiffRev(null)
    setDiffText('')
    api
      .revisions(note.id)
      .then((list) => setRevisions(list))
      .catch(() => setRevisions([]))
  }, [note.id, note.updated_at])

  const patch = (payload) => {
    onSave(payload)
    setDirty(false)
  }

  return (
    <article className="note-detail">
      <div className="meta-grid">
        <div>
          <label>分类</label>
          <select
            value={note.category_id || ''}
            onChange={(event) => patch({ category_id: Number(event.target.value) })}
          >
            {categories.map((category) => (
              <option key={category.id} value={category.id}>
                {category.name}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label>标签</label>
          <input
            value={tagInput}
            placeholder="逗号分隔，如 AI, Agent"
            onChange={(event) => {
              setTagInput(event.target.value)
              setDirty(true)
            }}
            onBlur={() =>
              patch({
                tags: tagInput
                  .split(/[,，#\s]+/)
                  .map((item) => item.trim())
                  .filter(Boolean),
              })
            }
          />
        </div>
        <div className="meta-links">
          <span>作者 {note.author || '未知'}</span>
          {note.source_url && (
            <a href={note.source_url} target="_blank" rel="noreferrer">
              看原视频
            </a>
          )}
          <a href={api.exportUrl(note.id)} download>
            导出 Markdown
          </a>
          <a href={api.exportUrl(note.id, 'wiki')} download title="带 YAML frontmatter、不含评论区噪声，给 LLM Wiki / Obsidian 用">
            导出 Wiki 版
          </a>
          <button
            type="button"
            className="link-button"
            disabled={busy || !(material.page_text || material.transcript)}
            onClick={() => onResummarize?.(note.id)}
            title="拿库里已有的页面文本和文字稿重新问一次模型"
          >
            {busy ? '重跑中…' : '重新总结'}
          </button>
          <button
            type="button"
            className="link-button"
            disabled={!material.transcript_raw}
            onClick={() => onReplayTerms?.(note.id)}
            title="用当前术语表把文字稿重新套一遍（原始转写仍在库里）"
          >
            重刷术语
          </button>
          {revisions.length > 0 && (
            <span className="tiny muted">修订 {revisions.length} 版</span>
          )}
        </div>
      </div>

      {(material.summary_points || []).length > 0 && (
        <Section title="AI 总结的核心要点">
          <ol className="points">
            {material.summary_points.map((point, index) => (
              <li key={index}>{point}</li>
            ))}
          </ol>
        </Section>
      )}

      {material.page_text && (
        <Section title="页面文本" collapsible defaultOpen={false}>
          <pre className="doc">{material.page_text}</pre>
        </Section>
      )}

      {material.transcript && (
        <Section title="视频文字稿" count={countSegments(material.transcript)} collapsible>
          <pre className="doc transcript">{material.transcript}</pre>
          <p className="muted tiny">
            {material.asr_engine || 'SenseVoice'} ·{' '}
            {material.asr_ms ? `${(material.asr_ms / 1000).toFixed(1)}s` : '转写耗时未记录'}
            {note.degraded_reason ? ` · 降级：${note.degraded_reason}` : ''}
          </p>
        </Section>
      )}

      <Section title="我的思考">
        <textarea
          rows={6}
          value={thoughts}
          placeholder="看完这段视频，我准备怎么用？"
          onChange={(event) => {
            setThoughts(event.target.value)
            setDirty(true)
          }}
        />
        <div className="save-row">
          <button
            type="button"
            className="primary"
            disabled={!dirty}
            onClick={() => patch({ my_thoughts: thoughts })}
          >
            保存思考
          </button>
          {dirty && <span className="muted small">有未保存的改动</span>}
        </div>
      </Section>

      {revisions.length > 0 && (
        <Section title="修订历史" collapsible defaultOpen={false}>
          <ul className="rows revisions">
            {revisions.map((revision) => (
              <li key={revision.rev_no} className="row">
                <div>
                  <strong>r{revision.rev_no}</strong>
                  <span className="muted small">
                    {' '}
                    {revision.author} · {revision.created_at.slice(0, 16).replace('T', ' ')} ·{' '}
                    {revision.changed_fields}
                  </span>
                </div>
                <div className="row-actions">
                  <button
                    type="button"
                    className="ghost small"
                    onClick={() => toggleDiff(revision.rev_no)}
                  >
                    {diffRev === revision.rev_no ? '收起对比' : '对比现在'}
                  </button>
                  <button
                    type="button"
                    className="ghost small"
                    onClick={() => onRestore?.(revision.rev_no)}
                  >
                    回滚到这一版
                  </button>
                </div>
              </li>
            ))}
          </ul>
          {diffRev !== null && (
            <pre className="diff">
              {diffLoading ? '加载中…' : diffText || '（与当前内容没有差异）'}
            </pre>
          )}
        </Section>
      )}
    </article>
  )
}
