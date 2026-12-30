import { useEffect, useState } from 'react'
import { api } from '../api'

const TABS = [
  ['llm', '大模型'],
  ['terms', '术语表'],
  ['cats', '分类'],
  ['tags', '标签'],
  ['paths', '路径与参数'],
]

export default function SettingsPanel({ open, onClose, onChanged }) {
  const [tab, setTab] = useState('llm')
  const [profiles, setProfiles] = useState([])
  const [settings, setSettings] = useState({})
  const [tags, setTags] = useState([])
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')

  useEffect(() => {
    if (!open) return
    setMessage('')
    setError('')
    api.llmProfiles().then(setProfiles).catch((err) => setError(err.message))
    api.settings().then(setSettings).catch((err) => setError(err.message))
    api.tagList().then(setTags).catch((err) => setError(err.message))
  }, [open])

  if (!open) return null

  const reloadProfiles = async () => {
    setProfiles(await api.llmProfiles())
    onChanged?.()
  }

  return (
    <div className="overlay" role="dialog" aria-label="设置">
      <div className="sheet">
        <header className="sheet-head">
          <h2>设置</h2>
          <div className="tabs">
            {TABS.map(([key, label]) => (
              <button
                key={key}
                type="button"
                className={tab === key ? 'tab active' : 'tab'}
                onClick={() => setTab(key)}
              >
                {label}
              </button>
            ))}
          </div>
          <button type="button" className="ghost" onClick={onClose}>
            关闭
          </button>
        </header>

        {error && <p className="error-text">{error}</p>}
        {message && <p className="hint">{message}</p>}

        {tab === 'llm' && (
          <LlmTab
            profiles={profiles}
            setMessage={setMessage}
            setError={setError}
            reload={reloadProfiles}
          />
        )}
        {tab === 'terms' && (
          <TermsTab setMessage={setMessage} setError={setError} onChanged={onChanged} />
        )}
        {tab === 'paths' && (
          <PathsTab
            settings={settings}
            setSettings={setSettings}
            setMessage={setMessage}
            setError={setError}
            onChanged={onChanged}
          />
        )}
        {tab === 'cats' && (
          <CatsTab setMessage={setMessage} setError={setError} onChanged={onChanged} />
        )}
        {tab === 'tags' && (
          <TagsTab tags={tags} setTags={setTags} setMessage={setMessage} setError={setError} onChanged={onChanged} />
        )}
      </div>
    </div>
  )
}

function LlmTab({ profiles, reload, setMessage, setError }) {
  const [draft, setDraft] = useState({
    name: '',
    model: '',
    api_key: '',
    base_url: 'https://api.deepseek.com',
  })

  const submit = async (event) => {
    event.preventDefault()
    setError('')
    try {
      await api.createProfile({ ...draft, is_active: profiles.length === 0 })
      setDraft({ name: '', model: '', api_key: '', base_url: draft.base_url })
      setMessage('已新增配置')
      await reload()
    } catch (err) {
      setError(err.message)
    }
  }

  const run = async (fn, okText) => {
    setError('')
    try {
      await fn()
      setMessage(okText)
      await reload()
    } catch (err) {
      setError(err.message)
    }
  }

  return (
    <div className="sheet-body">
      <ul className="rows">
        {profiles.map((profile) => (
          <li key={profile.id} className="row">
            <div>
              <strong>{profile.name}</strong>
              <span className="muted small">
                {' '}
                {profile.model} · {profile.base_url || '默认端点'} · {profile.api_key_masked || '未填 key'}
              </span>
              {profile.last_test_at && (
                <span className={profile.last_test_ok ? 'pill ok' : 'pill bad'}>
                  {profile.last_test_ok ? '连通' : '失败'} {profile.last_test_ms ?? 0}ms
                  {profile.last_test_message ? ` · ${profile.last_test_message}` : ''}
                </span>
              )}
            </div>
            <div className="row-actions">
              {profile.is_active ? (
                <span className="pill ok">使用中</span>
              ) : (
                <button type="button" className="ghost small" onClick={() => run(() => api.activateProfile(profile.id), '已切换')}>
                  设为当前
                </button>
              )}
              <button type="button" className="ghost small" onClick={() => run(() => api.testProfile(profile.id), '已测试')}>
                测试
              </button>
              <button
                type="button"
                className="ghost small danger"
                onClick={() => run(() => api.deleteProfile(profile.id), '已删除')}
              >
                删除
              </button>
            </div>
          </li>
        ))}
        {profiles.length === 0 && <li className="muted small">还没有配置，填下面表单新增一个。</li>}
      </ul>

      <form className="grid-form" onSubmit={submit}>
        <label>
          名称
          <input value={draft.name} onChange={(e) => setDraft({ ...draft, name: e.target.value })} placeholder="DeepSeek" />
        </label>
        <label>
          模型
          <input value={draft.model} onChange={(e) => setDraft({ ...draft, model: e.target.value })} placeholder="deepseek-chat" />
        </label>
        <label>
          Base URL
          <input value={draft.base_url} onChange={(e) => setDraft({ ...draft, base_url: e.target.value })} />
        </label>
        <label>
          API Key
          <input
            value={draft.api_key}
            onChange={(e) => setDraft({ ...draft, api_key: e.target.value })}
            placeholder="sk-…（明文存本机 SQLite）"
          />
        </label>
        <button type="submit" className="primary">
          新增配置
        </button>
      </form>
    </div>
  )
}

function TermsTab({ setMessage, setError, onChanged }) {
  const [terms, setTerms] = useState([])
  const [draft, setDraft] = useState({ wrong: '', right: '', is_regex: true })
  const [sample, setSample] = useState(
    '比如转写里常出现 TALKEN 和 PROMT，应该替换成 Token 和 Prompt。'
  )
  const [preview, setPreview] = useState(null)
  const [replay, setReplay] = useState(null)

  const refresh = async () => {
    setTerms(await api.terms())
  }

  useEffect(() => {
    refresh().catch((err) => setError(err.message))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const run = async (fn, okText) => {
    setError('')
    try {
      const result = await fn()
      if (okText) setMessage(okText)
      await refresh()
      onChanged?.()
      return result
    } catch (err) {
      setError(err.message)
      return null
    }
  }

  const add = async (event) => {
    event.preventDefault()
    if (!draft.wrong.trim() || !draft.right.trim()) return
    const done = await run(() => api.createTerm(draft), '已新增规则')
    if (done) setDraft({ wrong: '', right: '', is_regex: draft.is_regex })
  }

  const doPreview = async () => {
    setError('')
    try {
      setPreview(await api.previewTerms(sample))
    } catch (err) {
      setError(err.message)
    }
  }

  const doReplay = async (dryRun) => {
    setError('')
    try {
      const result = await api.replayTerms({ dry_run: dryRun })
      setReplay(result)
      setMessage(
        dryRun
          ? `预览：${result.changed} 篇会被改写（未写库）`
          : `已重刷 ${result.changed} 篇`,
      )
      if (!dryRun) onChanged?.()
    } catch (err) {
      setError(err.message)
    }
  }

  return (
    <div className="sheet-body">
      <p className="muted small">
        SenseVoice 把稳定错听的词映射回正确术语。拉丁词按词边界替换（不会改掉 tokenizer 里的 token），
        中文短语按字面替换。改完可以用「重刷」把已有笔记的文字稿重新套一遍。
      </p>

      <div className="preview-box">
        <textarea
          rows={3}
          value={sample}
          onChange={(e) => setSample(e.target.value)}
          placeholder="粘一段转写文字，先看替换效果"
        />
        <div className="save-row">
          <button type="button" className="ghost small" onClick={doPreview}>
            预览替换
          </button>
          <button type="button" className="ghost small" onClick={() => doReplay(true)}>
            预览全库影响
          </button>
          <button type="button" className="primary small" onClick={() => doReplay(false)}>
            全库重刷文字稿
          </button>
        </div>
        {preview && (
          <div className="preview-result">
            <p className="small">
              命中 {preview.hits.length} 条规则：
              {preview.hits.map((hit) => `${hit.wrong}×${hit.count}`).join('，') || '无'}
            </p>
            <pre className="doc">{preview.after}</pre>
          </div>
        )}
        {replay && (
          <p className="small muted">
            扫描 {replay.scanned} 篇，需改写 {replay.changed} 篇
            {!replay.dry_run && '（已写库并各存一版修订）'}
          </p>
        )}
      </div>

      <ul className="rows">
        {terms.map((term) => (
          <li key={term.id} className="row">
            <div>
              <strong>{term.wrong}</strong>
              <span className="muted small"> → {term.right}</span>
              <span className="muted small"> · 命中 {term.hit_count}</span>
              <span className="pill">{term.is_regex ? '词边界' : '字面'}</span>
            </div>
            <div className="row-actions">
              <button
                type="button"
                className={term.enabled ? 'ghost small' : 'ghost small danger'}
                onClick={() => run(() => api.patchTerm(term.id, { enabled: !term.enabled }), term.enabled ? '已停用' : '已启用')}
              >
                {term.enabled ? '停用' : '启用'}
              </button>
              <button
                type="button"
                className="ghost small danger"
                onClick={() => run(() => api.deleteTerm(term.id), '已删除规则')}
              >
                删除
              </button>
            </div>
          </li>
        ))}
      </ul>

      <form className="grid-form" onSubmit={add}>
        <label>
          错听的词
          <input value={draft.wrong} onChange={(e) => setDraft({ ...draft, wrong: e.target.value })} placeholder="TALKEN" />
        </label>
        <label>
          正确术语
          <input value={draft.right} onChange={(e) => setDraft({ ...draft, right: e.target.value })} placeholder="Token" />
        </label>
        <label className="inline">
          <input
            type="checkbox"
            checked={draft.is_regex}
            onChange={(e) => setDraft({ ...draft, is_regex: e.target.checked })}
          />
          按词边界匹配（拉丁词勾上，中文别勾）
        </label>
        <button type="submit" className="primary">
          新增规则
        </button>
      </form>
    </div>
  )
}

const PATH_FIELDS = [
  ['cookies_path', 'Cookies 文件'],
  ['asr_model_dir', 'SenseVoice 模型目录'],
  ['vad_model_path', 'VAD 模型'],
  ['ffmpeg_path', 'ffmpeg 可执行文件'],
  ['export_dir', '留音频的导出目录'],
]

function PathsTab({ settings, setSettings, setMessage, setError, onChanged }) {
  const [draft, setDraft] = useState({})
  useEffect(() => setDraft({}), [settings])

  const save = async (payload) => {
    setError('')
    try {
      const next = await api.patchSettings(payload)
      setSettings(next)
      setDraft({})
      setMessage('已保存')
      onChanged?.()
    } catch (err) {
      setError(err.message)
    }
  }

  return (
    <div className="sheet-body">
      <table className="kv">
        <tbody>
          {PATH_FIELDS.map(([key, label]) => (
            <tr key={key}>
              <th>{label}</th>
              <td>
                <input
                  value={draft[key] ?? settings[key] ?? ''}
                  onChange={(e) => setDraft({ ...draft, [key]: e.target.value })}
                />
                {settings[`${key}_exists`] !== undefined && (
                  <span className={settings[`${key}_exists`] ? 'pill ok' : 'pill bad'}>
                    {settings[`${key}_exists`] ? '存在' : '缺失'}
                  </span>
                )}
              </td>
            </tr>
          ))}
          <tr>
            <th>提示词上限（页面文本）</th>
            <td>
              <input
                value={draft.page_text_prompt_limit ?? settings.page_text_prompt_limit ?? ''}
                onChange={(e) => setDraft({ ...draft, page_text_prompt_limit: e.target.value })}
              />
            </td>
          </tr>
          <tr>
            <th>提示词上限（文字稿）</th>
            <td>
              <input
                value={draft.transcript_prompt_limit ?? settings.transcript_prompt_limit ?? ''}
                onChange={(e) => setDraft({ ...draft, transcript_prompt_limit: e.target.value })}
              />
            </td>
          </tr>
          <tr>
            <th>保留音频</th>
            <td>
              <label className="inline">
                <input
                  type="checkbox"
                  checked={(draft.keep_audio ?? settings.keep_audio) === '1'}
                  onChange={(e) => save({ keep_audio: e.target.checked })}
                />
                勾选后音频会留在导出目录，默认关闭
              </label>
            </td>
          </tr>
        </tbody>
      </table>
      <div className="save-row">
        <button type="button" className="primary" disabled={Object.keys(draft).length === 0} onClick={() => save(draft)}>
          保存改动
        </button>
      </div>
    </div>
  )
}

const CAT_COLORS = ['#5b7d6b', '#8a6b4a', '#5a6e8c', '#8c5a6b', '#6b5a8c']

function CatsTab({ setMessage, setError, onChanged }) {
  const [items, setItems] = useState([])
  const [editing, setEditing] = useState({})
  const [draft, setDraft] = useState({ name: '', color: CAT_COLORS[0] })

  const refresh = async () => {
    setItems(await api.categories())
    onChanged?.()
  }

  useEffect(() => {
    refresh().catch((err) => setError(err.message))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const run = async (fn, okText) => {
    setError('')
    try {
      await fn()
      setMessage(okText)
      await refresh()
    } catch (err) {
      setError(err.message)
    }
  }

  const rename = async (cat) => {
    const name = (editing[cat.id] ?? '').trim()
    setEditing({ ...editing, [cat.id]: undefined })
    if (!name || name === cat.name) return
    await run(() => api.patchCategory(cat.id, { name }), '已改名')
  }

  const remove = async (cat) => {
    setError('')
    try {
      await api.deleteCategory(cat.id)
      setMessage('已删除分类')
      await refresh()
    } catch (err) {
      setError(err.message)
    }
  }

  const add = async (event) => {
    event.preventDefault()
    if (!draft.name.trim()) return
    setError('')
    try {
      await api.createCategory({ name: draft.name.trim(), color: draft.color })
      setDraft({ name: '', color: draft.color })
      setMessage('已新增分类')
      await refresh()
    } catch (err) {
      setError(err.message)
    }
  }

  return (
    <div className="sheet-body">
      <p className="muted small">
        每篇笔记只能落一个分类，提交时选默认值。有笔记的分类不能删，先把笔记改到别的分类。
      </p>
      <ul className="rows">
        {items.map((cat) => (
          <li key={cat.id} className="row">
            <div>
              <span className="swatch" style={{ background: cat.color || 'var(--line)' }} />
              <strong>{cat.name}</strong>
              <span className="muted small"> {cat.count} 篇</span>
            </div>
            <div className="row-actions">
              <input
                className="tight"
                placeholder="新名字"
                value={editing[cat.id] ?? ''}
                onChange={(e) => setEditing({ ...editing, [cat.id]: e.target.value })}
                onKeyDown={(e) => e.key === 'Enter' && rename(cat)}
              />
              <button type="button" className="ghost small" onClick={() => rename(cat)}>
                改名
              </button>
              <button
                type="button"
                className="ghost small danger"
                disabled={cat.count > 0 || items.length <= 1}
                title={cat.count > 0 ? '分类下还有笔记' : items.length <= 1 ? '至少保留一个' : ''}
                onClick={() => remove(cat)}
              >
                删除
              </button>
            </div>
          </li>
        ))}
        {items.length === 0 && <li className="muted small">还没有分类。</li>}
      </ul>

      <form className="grid-form" onSubmit={add}>
        <label>
          新分类名
          <input
            value={draft.name}
            onChange={(e) => setDraft({ ...draft, name: e.target.value })}
            placeholder="比如 论文 / 英语"
          />
        </label>
        <label>
          颜色
          <select
            value={draft.color}
            onChange={(e) => setDraft({ ...draft, color: e.target.value })}
          >
            {CAT_COLORS.map((color) => (
              <option key={color} value={color}>
                {color}
              </option>
            ))}
          </select>
        </label>
        <button type="submit" className="primary">
          新增分类
        </button>
      </form>
    </div>
  )
}

function TagsTab({ tags, setTags, setMessage, setError, onChanged }) {
  const [editing, setEditing] = useState({})

  const refresh = async () => {
    setTags(await api.tagList())
    onChanged?.()
  }

  const rename = async (tag) => {
    const name = (editing[tag.id] ?? '').trim()
    if (!name || name === tag.name) {
      setEditing({ ...editing, [tag.id]: undefined })
      return
    }
    setError('')
    try {
      const result = await api.renameTag(tag.id, name)
      setMessage(result.merged ? '已合并到同名标签' : '已重命名')
      setEditing({ ...editing, [tag.id]: undefined })
      await refresh()
    } catch (err) {
      setError(err.message)
    }
  }

  const remove = async (tag) => {
    setError('')
    try {
      await api.deleteTag(tag.id)
      setMessage('已删除标签')
      await refresh()
    } catch (err) {
      setError(err.message)
    }
  }

  return (
    <div className="sheet-body">
      <p className="muted small">
        ASR 错听会造出一堆近义标签，这里改名就是合并：目标名已存在时会把两个标签的笔记并到一起。
      </p>
      <ul className="rows">
        {tags.map((tag) => (
          <li key={tag.id} className="row">
            <div>
              <strong>#{tag.name}</strong>
              <span className="muted small"> {tag.count} 篇</span>
            </div>
            <div className="row-actions">
              <input
                className="tight"
                placeholder="新名字"
                value={editing[tag.id] ?? ''}
                onChange={(e) => setEditing({ ...editing, [tag.id]: e.target.value })}
                onKeyDown={(e) => e.key === 'Enter' && rename(tag)}
              />
              <button type="button" className="ghost small" onClick={() => rename(tag)}>
                改名
              </button>
              <button type="button" className="ghost small danger" onClick={() => remove(tag)}>
                删除
              </button>
            </div>
          </li>
        ))}
        {tags.length === 0 && <li className="muted small">还没有标签。</li>}
      </ul>
    </div>
  )
}
