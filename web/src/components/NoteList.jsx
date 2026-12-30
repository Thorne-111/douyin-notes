export default function NoteList({ items, selectedId, onSelect }) {
  if (!items.length) {
    return <p className="muted small">还没有笔记。提交一个抖音链接试试。</p>
  }
  return (
    <ul className="notes">
      {items.map((note) => (
        <li key={note.id}>
          <button
            type="button"
            className={note.id === selectedId ? 'note-item active' : 'note-item'}
            onClick={() => onSelect(note.id)}
          >
            <span className="note-title">{note.title}</span>
            <span className="note-meta">
              <em>{note.category_name || '未分类'}</em>
              <span>{(note.created_at || '').slice(0, 10)}</span>
              {note.note_version && <span className="tiny">{note.note_version}</span>}
            </span>
            {note.excerpt && <span className="note-excerpt">{note.excerpt}</span>}
          </button>
        </li>
      ))}
    </ul>
  )
}
