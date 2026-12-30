# douyin-notes ｜ 抖音视频链接总结工具

输入抖音视频分享链接，自动解析视频标题、作者、原链接，生成结构化学习笔记（Markdown），
按领域分类存放，带自动目录，用于个人知识库沉淀。

## 网页版（v0.1，本机 localhost）

```bat
py -3 -m pip install -r requirements.txt      :: 首次：装依赖
py -3 -m playwright install chromium          :: 首次：装抓取用浏览器内核
启动网页.bat            # 自动开 http://127.0.0.1:5178
```

* 后端 `api/`（Flask + SQLite + 单线程任务队列 + SSE 进度）
* 前端 `web/`（Vite + React；改了前端要 `cd web && npm run build`）
* 顶栏「任务历史」可回看所有跑过的任务（网页提交 + 命令行），能按状态 / 来源筛选，失败能看到错误原文
* 两种导出：普通 Markdown（人看，带元数据清单）和 **Wiki 版**（带 YAML frontmatter、去掉页面文本里的评论区噪声、文件名 `日期-短标题.md`、不含 INDEX.md，给 LLM Wiki / Obsidian 用）
  * 单篇：`GET /api/notes/{id}/export.md?flavor=wiki`；全库：`GET /api/export.zip?flavor=wiki`
* 命令行版仍保留（和网页版共用同一套抓流 + SenseVoice + 数据库）：

```bat
py -m scripts.run "https://v.douyin.com/xxxx/" --category AI
```

  * 默认写 `data\app.db`，跑完的笔记会出现在网页的笔记列表里；同时写一条 `cli_` 前缀的任务记录，网页「任务」里也能看到这次命令行执行
  * 可选参数：`--db <路径>`（换库，比如验证用副本）、`--export-dir <目录>`（Markdown 落盘位置）、`--no-asr`（不转写）、`--no-summary`（不总结）、`--keep-audio`（保留音频）、`--headful`（显示浏览器）
  * `--category` 可省略，省略时落到「未分类」；分类不存在会自动建
* 接口契约见 `docs/design/0001-data-model-and-api.md`，实测记录见 `docs/web-mvp-report.md`

## 功能（验收标准）

1. 解析抖音分享链接，拿到视频标题、作者、原链接
2. 自动判断重复链接，相同链接不重复生成笔记
3. 用户可分类存放笔记，每类笔记自带目录，一目了然
4. 程序运行稳定，异常全部捕获，不会直接崩溃

## 目录约定

```
docs/        PRD、联调报告、评审报告
src/         核心实现（链接解析、笔记生成、去重、分类目录）
tests/       单元测试
scripts/     联调脚本与运行入口
notes/       生成的学习笔记（按分类组织，自动生成的目录索引）
logs/        运行日志
```

## 多 Agent 分工

| 角色 | Agent | 可写范围 |
| --- | --- | --- |
| planner | trae | docs/ |
| impl | codex | src/、tests/ |
| verify | trae | scripts/、logs/ |
| review | doubao / workbuddy | docs/review*.md |

## 环境变量（LLM 配置）

总结环节走 OpenAI 兼容接口，**不在代码里硬编码 key**，按以下顺序取值：

1. 网页「设置」里配置的 LLM Profile（写入本地 SQLite `data/app.db`，列表接口自动脱敏）
2. 环境变量兜底：

| 变量 | 含义 |
| --- | --- |
| `OPENAI_API_KEY` | 大模型 API Key |
| `OPENAI_BASE_URL` | 兼容端点，DeepSeek 填 `https://api.deepseek.com/v1`，OpenAI 留空走默认 |
| `OPENAI_MODEL` | 模型名，如 `deepseek-chat` / `gpt-4o-mini` |

ASR 基准脚本 `scripts/asr_ab_bench.py` 的路径同样不硬编码，通过 `--cookies / --model-root / --vad-path` 或环境变量 `DOUYIN_COOKIES_YML / SENSEVOICE_MODEL_ROOT / SILERO_VAD_PATH` 注入。

## License

[MIT](./LICENSE) © 2026 Thorne-111

## 免责声明

本项目仅供个人学习与研究使用，抓取的视频内容版权归原作者所有；请勿用于商业用途，遵守抖音用户协议与当地法律法规。运行产生的笔记文件（`notes/`、`data/app.db`）均为本地数据，不上传任何服务器。

