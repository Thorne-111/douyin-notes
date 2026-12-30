# 抓流与转写内嵌到进程内，SenseVoice 作唯一转写引擎

> Status: accepted（2026-12-27 收窄范围：本期不做跨机器部署与开源安装流程）

一次任务现在要开两次浏览器（元数据一次、外部 extract 脚本一次）、112 秒，且转写依赖 `多agent任务流测试项目/tools/` 下的外部脚本 —— 本项目拷到别处即断链。我们决定：把「拦截音频流 → ffmpeg 抽音频 → 转写」三步内嵌进服务，转写引擎从 `faster-whisper tiny` 换成 `sherpa-onnx SenseVoice int8`，用一次浏览器会话同时拿到元数据、页面文本和音频流地址。理由是 A/B 实测 SV 的术语还原度显著优于 tiny（Agent/幻觉/BUG/Context 不再被错听成 AZ/换决/罢个/抗Tex），而速度几乎相同（407 秒音频 10.8 s vs 9.35 s）；内嵌则同时解决可移植性与每条约 37 秒的重复页面加载。

## Considered Options

- **只换引擎、仍调外部脚本**：改动最小，但开源/换机时仍然跑不起来，等于把确定性问题往后拖。
- **内嵌但保留 faster-whisper 自动兜底**：多一条分支和 75 MB 模型下载，而转写失败本身已有「页面文本 + AI 要点」降级路径，收益不抵成本。
- **逐句断句 + 数字归一**：使用者只在要点存疑时回查文字稿片段，不做全读，半天的人工后处理换不来实际收益。

## Consequences

- 抖音改版（如 2026 年的 blob+MSE 播放改造）后的拦截规则由本项目自行维护，不再有外部作者兜底。
- 抓流必须做成可失败、可降级的一步：拿不到音频流不得影响元数据与页面文本，任务照常出 v3.x 笔记并标注「无文字稿」。
- 模型 233 MB 首次下载在当前网络下直连 GitHub 为 0 字节。本期只在 README 记录镜像前缀的手工命令，自动下载与校验脚本、requirements 钉版本、跨机器实测**推迟**，理由是本期目标为本机自用，这套工作约 1 人日且不改变可维护性本身。
- 内嵌时须逐条移植上游未提交补丁的经验（拦 `media-audio`、强制 CPU、ffmpeg 只抽音频不下载视频），并为 `browser_fetcher` 的抓流补一个基于本地 fixture 的契约测试，使抖音改版时能快速区分「拦截坏了」还是「转写坏了」。
- 实测（见 `docs/embed-fetch-report.md`）：单会话 52.2s + ffmpeg 3.7s = 55.9s，比旧链路 112s 省 56s。两条由此固化的硬约束：ffmpeg **不得携带 cookie**（67 个 cookie 拼成的请求头会触发 `overlong headers`，rc=-22，CDN 签名 URL 只需 UA+Referer）；`-headers` **只对 http(s) 源附加**（对本地文件是非法的，否则抓流链路无法离线复跑）。

- 文字稿保留 VAD 段级换行、无标点、数字为中文化词形；术语靠一张替换表兜底（Token / Prompt / Skill / Anthropic 等 20–30 条）。
- `src/asr.py`（whisper 路径）与 `tests/test_asr.py` 随引擎切换失去意义，实现阶段一并移除；`faster-whisper` 仅保留在 `scripts/asr_ab_bench.py` 作为对比手段。
