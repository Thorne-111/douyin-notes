# 抓取与转写必须在本机服务里同步执行，不做云端函数

> Status: accepted，其中「复用现有 extract 脚本」部分已被 ADR-0003 取代（改为进程内内嵌）。

抖音页面反爬依赖 Playwright 无头浏览器加登录态 cookies（`tools/douyin-video-analyzer-skill/scripts/config.yml`），视频转写依赖本机 extract 脚本以 CPU 模式跑 Whisper，实测单条任务 112 秒、脚本自身超时上限 900 秒。因此抓取与转写只能留在本机常驻服务中执行，Web 层不得把它们改写成无头云函数或前端直连。

## Consequences

- 任务必须异步化：提交即返回任务 ID，阶段进度通过 SSE 推给页面，浏览器关掉不中断。
- 服务需长期开机，机器休眠会中断任务；任务状态要能在服务重启后从 SQLite 恢复为「已中断」而不是永久卡在进行中。
- cookies 过期会让整条链路降级为只有元数据的笔记，设置页必须能显示 cookies 文件状态与最近一次取文字稿的成功时间。
- 任务执行并发固定为 1，避免多个 Playwright 实例争抢内存与网络。
