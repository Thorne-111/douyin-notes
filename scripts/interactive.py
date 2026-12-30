"""交互式启动入口：被 开始.bat 调用，负责接收用户输入并调用 process()。

bat 只负责起这个脚本，中文输入交互全部由 Python 处理（稳）。
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.run import process  # noqa: E402


def _ask(prompt: str, default: str | None = None) -> str:
    while True:
        try:
            value = input(prompt).strip()
        except EOFError:
            value = ""
        if value:
            return value
        if default is not None:
            print(f"（使用默认值：{default}）")
            return default
        print("输入不能为空，请重新输入。")


def main() -> int:
    print("=" * 44)
    print("   抖音视频总结工具")
    print("=" * 44)
    print()
    share = _ask("请粘贴抖音分享文本（含 v.douyin.com 链接），回车确认：\n> ")
    category = _ask("请输入分类名（如 AI / 理财 / 编程），回车确认：\n> ", default="未分类")

    print()
    print("开始抓取并生成笔记 ...")
    print("-" * 44)
    result = process(share, category)
    print("-" * 44)

    if result.get("ok"):
        print(f"[成功] 标题：{result.get('title')}")
        print(f"[成功] 作者：{result.get('author')}")
        print(f"[成功] 笔记：{result.get('note_path')}")
        print(f"[成功] 目录：{result.get('index_path')}")
        return 0
    if result.get("duplicate"):
        print(f"[跳过] {result.get('message')}")
        return 0
    print(f"[失败] {result.get('error_type')}：{result.get('message')}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
