"""把一条笔记（repo.get_note 的返回值）渲染成 Markdown。

单篇导出、修订存档、全库 zip 快照三个出口必须长得一样，所以统一在这里生成，
不要在 app.py 或 repo.py 里各写一份。
"""

from __future__ import annotations

import difflib
import re
from typing import Any
from urllib.parse import quote

# 页面文本里「评论区：」之后全是评论 DOM 文本（「2月前·山东」「作者赞过」这类），
# 对我们的知识库是纯噪声，wiki 导出时整段切掉。
_COMMENT_MARKERS = ("评论区：", "评论区:")
_HASHTAG_RE = re.compile(r"#[^#\s]+")
_SLUG_DROP = set('：:，,。.、；;！!？?（）()【】[]《》<>"\'“”‘’/\\|*%#~`+=')


def note_to_markdown(note: dict[str, Any]) -> str:
    material = note.get("material") or {}
    lines = [f"# {note['title']}", "", "## 元数据"]
    lines.append(f"- 作者：{note.get('author') or '未知'}")
    lines.append(f"- 原链接：{note.get('source_url') or ''}")
    lines.append(f"- 作品ID：{note.get('aweme_id')}")
    lines.append(f"- 分类：{note.get('category_name')}")
    if note.get("published_at"):
        lines.append(f"- 发布日期：{note['published_at']}")
    lines.append(f"- 收录日期：{(note.get('created_at') or '')[:10]}")
    lines.append(f"- 笔记形态：{note.get('note_version') or ''}")
    lines.append("")
    if note.get("tags"):
        lines.append("## 话题标签")
        lines.append(" ".join(f"#{tag}" for tag in note["tags"]))
        lines.append("")
    if material.get("page_text"):
        lines += ["## 页面文本", material["page_text"], ""]
    if material.get("transcript"):
        lines += ["## 视频文字稿", material["transcript"], ""]
    points = material.get("summary_points") or []
    if points:
        lines.append("## AI 总结的核心要点")
        lines += [f"{index}. {point}" for index, point in enumerate(points, 1)]
        lines.append("")
    if note.get("my_thoughts"):
        lines += ["## 我的思考", note["my_thoughts"], ""]
    return "\n".join(lines).rstrip() + "\n"


def safe_filename(title: str, fallback: str = "未命名笔记", limit: int = 60) -> str:
    """文件名去掉 Windows/macOS 都不接受的字符，避免 zip 里出现非法名。

    顺带把话题里的 ``#`` 去掉：抖音标题里常带一堆 #话题，留在文件名里既难看，
    又会让 Markdown 链接在 GitHub / 编辑器里断掉。
    """

    cleaned = "".join("_" if char in '\\/:*?"<>|#%' else char for char in (title or ""))
    cleaned = " ".join(cleaned.split()).strip(" .")
    return (cleaned[:limit] or fallback)


def clean_page_text(text: str) -> str:
    """页面文本洗成「只有视频本身的文字」：切掉评论区，去掉重复标题行。

    抓页面时把评论区 DOM 文本也一并取到了（「2月前·山东」「作者赞过」「展开1条回复」…），
    这些对 LLM 建知识库是纯噪声，所以从「评论区：」处整段截断。
    剩下的如果只剩一句「标题：xxx」，等同于标题本身，直接丢掉。
    """

    value = (text or "").strip()
    if not value:
        return ""
    for marker in _COMMENT_MARKERS:
        head, sep, _tail = value.partition(marker)
        if sep:
            value = head.strip()
            break
    kept = [
        line for line in value.splitlines()
        if not line.strip().startswith(("标题：", "标题:"))
    ]
    cleaned = "\n".join(kept).strip()
    # 太短的基本都是标题残渣 / 页面按钮文字（「分享」「回复」这类），进知识库只会污染检索
    return cleaned if len(cleaned) >= 12 else ""


def _yaml_str(value: Any) -> str:
    text = str(value or "").replace("\\", "\\\\").replace('"', '\\"')
    return f'"{text}"'


def wiki_filename(note: dict[str, Any], limit: int = 24) -> str:
    """wiki 导出的文件名：``2026-12-27-八大AI核心概念.md``。

    去掉 ``#话题``（标题里常带一串，留在名字里又长又难看）、去掉中英文标点与空格，
    前缀日期让文件天然按时间排序；同名冲突由调用方加 id 后缀解决。
    """

    title = _HASHTAG_RE.sub(" ", note.get("title") or "")
    slug = "".join(
        char for char in title if char not in _SLUG_DROP and not char.isspace()
    )
    slug = slug[:limit].strip(" .-") or (note.get("aweme_id") or "笔记")
    stamp = str(note.get("created_at") or note.get("fetched_at") or "")[:10]
    return f"{stamp}-{slug}.md" if stamp else f"{slug}.md"


def note_to_wiki_markdown(note: dict[str, Any]) -> str:
    """给 LLM Wiki / Obsidian 这类知识库用的版本。

    与 ``note_to_markdown`` 的区别：元数据从正文搬到 YAML frontmatter（机器可读）、
    页面文本切掉评论区、要点提到最前面（这是最值钱的部分），不写 ``#话题`` 行。
    """

    material = note.get("material") or {}
    tags = [str(tag) for tag in (note.get("tags") or [])]
    tag_yaml = "[" + ", ".join(_yaml_str(tag) for tag in tags) + "]"
    stamp = str(note.get("created_at") or "")[:10]

    lines = [
        "---",
        f"title: {_yaml_str(note.get('title'))}",
        f"source: {_yaml_str(note.get('source_url'))}",
        f"aweme_id: {_yaml_str(note.get('aweme_id'))}",
        f"author: {_yaml_str(note.get('author') or '未知')}",
        f"category: {_yaml_str(note.get('category_name'))}",
        f"tags: {tag_yaml}",
        f"note_version: {_yaml_str(note.get('note_version'))}",
        f"collected_at: {_yaml_str(stamp)}",
        "---",
        "",
        f"# {note.get('title') or '未命名笔记'}",
        "",
    ]

    points = material.get("summary_points") or []
    if points:
        lines.append("## 核心要点")
        lines += [f"{index}. {point}" for index, point in enumerate(points, 1)]
        lines.append("")

    if material.get("transcript"):
        lines += ["## 视频文字稿", material["transcript"], ""]

    page_text = clean_page_text(material.get("page_text") or "")
    if page_text:
        lines += ["## 页面文本", page_text, ""]

    if note.get("my_thoughts"):
        lines += ["## 我的思考", note["my_thoughts"], ""]

    return "\n".join(lines).rstrip() + "\n"


def parse_note_markdown(markdown: str) -> dict[str, Any]:
    """把 note_to_markdown 生成的 Markdown 解回字段，供「回滚到某一版」使用。

    只解析我们自己写的固定结构（二级标题 + 固定小标题），不做通用 Markdown 解析；
    结构对不上就返回空 dict，调用方据此拒绝回滚，而不是猜。
    """

    result: dict[str, Any] = {}
    section = ""
    buffer: dict[str, list[str]] = {}
    for raw in (markdown or "").splitlines():
        line = raw.rstrip()
        if line.startswith("# ") and "title" not in result:
            result["title"] = line[2:].strip()
            continue
        if line.startswith("## "):
            section = line[3:].strip()
            buffer[section] = []
            continue
        if section:
            buffer[section].append(line)

    def body(name: str) -> str:
        return "\n".join(buffer.get(name, [])).strip("\n").strip()

    for line in buffer.get("元数据", []):
        text = line.strip().lstrip("-").strip()
        if text.startswith("原链接："):
            result["source_url"] = text[4:].strip()
        elif text.startswith("作品ID："):
            result["aweme_id"] = text[4:].strip()
        elif text.startswith("分类："):
            result["category_name"] = text[3:].strip()
        elif text.startswith("笔记形态："):
            result["note_version"] = text[5:].strip()
        elif text.startswith("作者："):
            result["author"] = text[3:].strip()

    tag_line = body("话题标签")
    if tag_line:
        result["tags"] = [item.lstrip("#").strip() for item in tag_line.split() if item.strip("# ")]

    page_text = body("页面文本")
    if page_text:
        result["page_text"] = page_text
    transcript = body("视频文字稿")
    if transcript:
        result["transcript"] = transcript

    points: list[str] = []
    for line in buffer.get("AI 总结的核心要点", []):
        text = line.strip()
        if not text:
            continue
        head, _, rest = text.partition(". ")
        if head.isdigit() and rest:
            points.append(rest.strip())
        elif text[0].isdigit():
            points.append(text.split(" ", 1)[-1].strip())
    if points:
        result["summary_points"] = points

    thoughts = body("我的思考")
    if thoughts:
        result["my_thoughts"] = thoughts
    return result


def unified_diff(before: str, after: str, before_label: str, after_label: str) -> str:
    diff = difflib.unified_diff(
        (before or "").splitlines(),
        (after or "").splitlines(),
        fromfile=before_label,
        tofile=after_label,
        lineterm="",
        n=2,
    )
    return "\n".join(diff)


def library_index(notes: list[dict[str, Any]], exported_at: str) -> str:
    """zip 快照里的一次性 INDEX.md（不落盘、不进库，所以不会腐烂）。"""

    lines = ["# 抖音学习笔记 · 全库快照", ""]
    lines.append(f"导出时间：{exported_at}")
    lines.append(f"共 {len(notes)} 篇")
    lines.append("")
    by_category: dict[str, list[dict[str, Any]]] = {}
    for note in notes:
        by_category.setdefault(note.get("category_name") or "未分类", []).append(note)
    for category, items in by_category.items():
        lines.append(f"## {category}（{len(items)}）")
        for note in items:
            link = quote(note["zip_path"])
            lines.append(
                f"- [{note['title']}]({link}) · {(note.get('created_at') or '')[:10]} · {note.get('note_version')}"
            )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
