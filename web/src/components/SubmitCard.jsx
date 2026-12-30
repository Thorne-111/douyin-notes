import { useEffect, useState } from 'react'

const EXAMPLES = [
  '复制抖音 App 的分享文本：3.14 复制打开抖音，看看【作者的作品】… https://v.douyin.com/xxxx/',
  '也可以直接粘贴 https://www.douyin.com/video/7693491362343226662',
]

const NEW_CATEGORY = '__new__'

export default function SubmitCard({ categories, onSubmit, onCreateCategory }) {
  const [text, setText] = useState('')
  const [categoryId, setCategoryId] = useState(null)
  const [busy, setBusy] = useState(false)
  const [hint, setHint] = useState('')
  // 下拉里选「+ 新建分类…」时展开的行内输入框
  const [creating, setCreating] = useState(false)
  const [newName, setNewName] = useState('')
  const [creatingBusy, setCreatingBusy] = useState(false)
  const [createError, setCreateError] = useState('')

  useEffect(() => {
    if (categoryId === null && categories.length) setCategoryId(categories[0].id)
  }, [categories, categoryId])

  const handle = async (event) => {
    event.preventDefault()
    if (!text.trim() || busy || creating) return
    setBusy(true)
    setHint('')
    const accepted = await onSubmit(text.trim(), categoryId)
    setBusy(false)
    if (accepted) {
      setText('')
      setHint('已入队，进度看下方')
    }
  }

  const selectCategory = (event) => {
    const value = event.target.value
    if (value === NEW_CATEGORY) {
      setCreating(true)
      setNewName('')
      setCreateError('')
      return
    }
    setCreating(false)
    setCategoryId(Number(value))
  }

  const submitNewCategory = async () => {
    const name = newName.trim()
    if (!name || creatingBusy) return
    setCreatingBusy(true)
    setCreateError('')
    try {
      const created = await onCreateCategory(name)
      if (created?.id) {
        setCategoryId(created.id)
        setHint(`已新建分类「${created.name}」，这次笔记就存到它下面`)
      }
      setCreating(false)
      setNewName('')
    } catch (err) {
      setCreateError(err.message || '新建失败')
    } finally {
      setCreatingBusy(false)
    }
  }

  return (
    <section className="panel submit-panel">
      <div className="panel-head">
        <h2>新建笔记</h2>
        <span className="muted">粘贴分享文本</span>
      </div>
      <form onSubmit={handle}>
        <textarea
          rows={4}
          value={text}
          placeholder={EXAMPLES[0]}
          onChange={(event) => setText(event.target.value)}
          onKeyDown={(event) => {
            if ((event.metaKey || event.ctrlKey) && event.key === 'Enter') handle(event)
          }}
        />
        <div className="submit-row">
          <select value={creating ? NEW_CATEGORY : (categoryId ?? '')} onChange={selectCategory}>
            {categories.map((category) => (
              <option key={category.id} value={category.id}>
                {category.name}
              </option>
            ))}
            <option value={NEW_CATEGORY}>+ 新建分类…</option>
          </select>
          <button type="submit" className="primary" disabled={busy || creating || !text.trim()}>
            {busy ? '提交中…' : '开始整理'}
          </button>
        </div>

        {creating && (
          <div className="submit-row new-category-row">
            <input
              autoFocus
              className="search"
              maxLength={20}
              value={newName}
              placeholder="新分类名，1–20 字"
              onChange={(event) => {
                setNewName(event.target.value)
                setCreateError('')
              }}
              onKeyDown={(event) => {
                if (event.key === 'Enter') {
                  event.preventDefault()
                  submitNewCategory()
                }
                if (event.key === 'Escape') setCreating(false)
              }}
            />
            <button
              type="button"
              className="primary"
              disabled={creatingBusy || !newName.trim()}
              onClick={submitNewCategory}
            >
              {creatingBusy ? '创建中…' : '建好并选中'}
            </button>
            <button type="button" className="ghost" onClick={() => setCreating(false)}>
              取消
            </button>
          </div>
        )}
        {createError && <p className="error-text">{createError}</p>}
        {hint && <p className="hint">{hint}</p>}
      </form>
    </section>
  )
}
