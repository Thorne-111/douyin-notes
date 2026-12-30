# ASR 引擎 A/B 验证报告

> 日期：2026-12-27 ｜ 样本：抖音视频 `7693491362343226662`《AI大模型面试：一次讲透八大AI核心概念》｜
> 引擎：faster-whisper `tiny`（现行） vs sherpa-onnx `SenseVoice int8 (2025-09-09)`（候选）

## 1. 测试条件

- 音频：Playwright 拦截 `media-audio` 流 → ffmpeg 转 16kHz 单声道，时长 **406.8 秒**（6 分 47 秒），12.4 MB
- 设备：本机 CPU（torch 为 2.16.0+cpu，无 CUDA），两个引擎均为 int8、CPU、单次冷启动
- 脚本：`scripts/asr_ab_bench.py`（可复跑：`py -3 scripts\asr_ab_bench.py --run`）
- 原始产物：`logs/asr-ab/tiny.txt`、`sensevoice.txt`、`sensevoice_itn0.txt`、`metrics.json`

## 2. 量化指标

| 指标 | faster-whisper tiny | SenseVoice int8 | 差异 |
| --- | --- | --- | --- |
| 转写耗时 | 9.35 s | 10.8 s | +1.45 s |
| 实时率 RTF | 0.023 | 0.027 | 基本持平，都远快于实时 |
| 段数 | 53 | 32 | tiny 切得更碎 |
| 总字符数 | 3067 | 3254 | +6% |
| 汉字数 | 2430 | 2609 | +7% |
| 英文词数 | 82 | 123 | SV 保留了更多英文术语 |
| 数字串数 | 28 | 0 | **SV 把数字全转成中文数词** |
| 标点数 | 有 | **0** | **SV 不输出标点** |
| 最长连续重复 | 1 | 2 | 均无幻觉复读 |
| 两版去标点文本相似度 | — | — | 0.74（差异属实质性，不是标点噪声） |
| 模型磁盘占用 | 75 MB | 233 MB（含 VAD 0.6 MB） | +158 MB |

## 3. 定性对比（人工比对同一句的转写结果）

| # | 视频原文（语义） | tiny 输出 | SenseVoice 输出 |
| --- | --- | --- | --- |
| 1 | 面试 AI 岗第一轮基本就问这八个词 | 念是AI搞第一轮基本就问着8个词 | 面试 A I 港第一轮基本就问这八个词 |
| 2 | 幻觉不是 BUG，是工作原理自带的副产品 | 这就是**换决**，换决不是**罢个** | 这就是幻觉，幻觉不是 **BUG** |
| 3 | 大语言模型是概率生成器，不是知识库 | **大雨M模型**是概率**生成气**，不是**知识哭** | 大语言模型是概率生成器，不是知识库 ✅ |
| 4 | Token 是模型处理文本的最小单位 | **偷肯**是模型处理文本的最小单位 | **TOLKEN / TOKEN** |
| 5 | Prompt 是你塞进上下文窗口里的工作指令 | **黄坤 / 胭胭 / Pront** | **PROMPT / PROMT** |
| 6 | Tool 就是给模型装上手脚 | **拓 / 拖** | **兔 / 吐** |
| 7 | Agent 的核心不是有工具，是有自主决策 | **AZ / AZes Go** | **AGENT / AGEN** |
| 8 | MCP 就是这个行业的 Type-C | 段尾字节乱码 `居�`，语义断裂 | MCP 就是这个行业的 **TYP C** |
| 9 | Anthropic 开源，2025 年 12 月捐给 Linux 基金会 | **安so pick**开员…**iZenTek AI 防电审** | **ANSO PICK** 开元…**AGENTIC AI FUNDATION** |
| 10 | 上下文窗口 | **抗Tex / Kontex** | **CONTEXT** ✅ |

**判读**：SenseVoice 在整体语义连贯性、专业名词还原度、无乱码三项上明显更好；短视频笔记最依赖的"这段到底在讲什么"它守住了。tiny 的问题不是个别错字，而是**术语系统性错听**（Agent→AZ、Skill→SGO、幻觉→换决、BUG→罢个），会把错误概念写进笔记，比没有笔记更糟。

## 4. 结论

**建议把 SenseVoice int8 作为主引擎，tiny 降为兜底。**

代价与补丁：

1. **无标点**：SV 输出整段无标点（ITN 开关都不影响）。按 VAD 段换行可缓解，但段内仍需断句，否则"我的思考"以外的原文块会很难读。
2. **数字中文化**："2025 年 12 月""200 万字"会变成"二零二五年十二月""两百万字"。检索和引用不友好，需要一步数字归一（正则把中文数词转回阿拉伯数字，或让大模型整理时顺手规范化）。
3. **磁盘 +158 MB、耗时 +1.5 秒**：在 406 秒音频的尺度上可忽略。
4. **英文术语仍需小词表兜底**：TOLKEN→Token、PROMT→Prompt、SKILE→Skill、ANSO PICK→Anthropic 这类，用一张 20～30 条的规则/替换表即可，成本极低、收益稳定（该领域术语高度集中）。

## 5. 顺带暴露的架构问题（需要拍板）

现在的链路是 `transcriber.py` 用 subprocess 调外部 `extract_douyin.py`，靠 **stdout 里 `[NN]` 行**取文字稿，超时上限 900 秒。而这个脚本真正做的三件事是：Playwright 拦音频流 → ffmpeg 抽音频 → whisper 转写。

既然 SV 能在进程内 10.8 秒跑完且不依赖 GPU，这三步都可以内嵌进 Web 服务：
- 抓音频流：已有 `browser_fetcher` 的 Playwright 基础设施，可加一个 `fetch_audio_url()`
- 抽音频：ffmpeg subprocess（这条保留，本来就要）
- 转写：进程内 sherpa-onnx（无 900 秒超时、无 stdout 解析）

这样能去掉"外部脚本 + 路径上溯 + stdout 解析"三个脆弱点，但也意味着 ADR-0002 里「复用现有 extract 脚本」这条要改写。**这件事需要你确认后我才动。**

## 6. 复现步骤

```powershell
py -3 -m pip install sherpa-onnx -i https://pypi.tuna.tsinghua.edu.cn/simple
# 模型（国内直连 GitHub 会卡 0 字节，用代理前缀）
curl.exe -L --ssl-no-revoke -o sensevoice-int8.tar.bz2 ^
  "https://gh-proxy.com/https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09.tar.bz2"
# 解压到 C:\Users\<user>\models\，VAD 放同目录
py -3 scripts\asr_ab_bench.py --prepare --run
```
