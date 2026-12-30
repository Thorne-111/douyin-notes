# 单进程 Flask + Vite 前端，SQLite 作为笔记事实源

Web 版要在保留现有 `src/` 抓取与总结能力的前提下重做界面，并把「文件系统 + INDEX.md」换成可检索的数据层。我们决定：后端用已装好的 Flask 承载 API 与静态站点，前端用 Vite + React 单独构建后由 Flask 托管，笔记以 SQLite 为主存、Markdown 作为导出格式。理由是三处硬约束——抓取必须复用 Playwright 与本地 cookies、转写必须复用本机 extract 脚本（CPU、可能跑十几分钟）、使用者只有本机一人，因此不需要独立部署形态；而界面美观与可维护性由 React 组件化解决，与后端分离即可。

## Considered Options

- **Next.js 全栈（Node）**：界面与部署体验最好，但抓取与转写仍需一个 Python 服务，最终变成双后端，个人项目维护成本不划算。
- **React SPA + 独立 API 服务 + Postgres**：面向多人上线才成立，本机自用属于过度设计。
- **纯文件系统 Markdown + INDEX.md**：改动最小，但列表、搜索、去重都要扫盘，且现有去重与分类计数的缺陷正来源于文件名当主键。

## Consequences

- 前端多一条 npm 构建链，日常改动要么跑 `npm run dev`，要么先 build 再启动后端。
- 笔记正文仍需能导出为 Markdown，因此渲染逻辑保留在 Python 侧，数据库存结构字段 + 原文块，不存 HTML。
- 命令行入口（`scripts/run.py`、`开始.bat`）保留为降级路径，与 Web 版共享 `src/`，两者都不在 `src/` 里塞 Web 专属逻辑。
