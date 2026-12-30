# 抖音视频笔记生成工具 PRD v3.0（ASR + 大模型总结）

## 1. 目标

解决 v2.0 笔记内容过于单薄的问题——核心要点只有套话，没有视频实质知识点。通过 ASR 语音转文字 + 大模型总结，生成有实质内容的视频笔记。

## 2. 范围

- 新增 `src/asr.py`：本地 ASR 模块（用 whisper）
- 新增 `src/summarizer.py`：大模型总结模块（用 OpenAI 兼容 API）
- 修改 `src/note_writer.py`：升级为 v3.0 格式（包含 ASR 转写 + AI 总结）
- 修改 `run.py`：集成 ASR 和总结流程
- 新增 `tests/test_asr.py`、`tests/test_summarizer.py`

## 3. 验收标准

### 3.1 功能验收

| 标准 | 判定 |
|---|---|
| 输入抖音链接，能抓取视频音频流 | PASS/FAIL |
| 音频流能通过 whisper 转写成文字 | PASS/FAIL |
| 转写文字能通过大模型总结成 5-8 条核心要点 | PASS/FAIL |
| 笔记输出到运行时脚本所在根目录（不是 Documents） | PASS/FAIL |

### 3.2 质量验收

| 标准 | 判定 |
|---|---|
| 核心要点非空，且每条有实质内容（不是套话） | PASS/FAIL |
| 笔记总字数 ≥ 500 字 | PASS/FAIL |
| 包含 ASR 转写原文（或截断版） | PASS/FAIL |
| 包含 AI 总结的核心要点 | PASS/FAIL |

### 3.3 技术验收

| 标准 | 判定 |
|---|---|
| 新增依赖：whisper（本地 ASR）、openai 兼容 API | PASS/FAIL |
| ASR 失败时降级到 v2.0 格式 | PASS/FAIL |
| 大模型 API 失败时降级到 v2.0 格式 | PASS/FAIL |
| 单测全绿 | PASS/FAIL |

## 4. 输出格式（v3.0）

```markdown
# {标题}

## 元数据
- 作者：{作者}
- 原链接：{链接}
- 作品ID：{ID}
- 发布日期：{日期}
- 收录日期：{日期}

## 互动数据
- 点赞：{数字}
- 评论：{数字}
- 收藏：{数字}
- 分享：{数字}

## 话题标签
#tag1 #tag2

## 视频描述
{描述全文}

## ASR 转写
{转写文字，截断到前 2000 字}

## AI 总结的核心要点
1. {要点1}
2. {要点2}
...
5. {要点5}

## 我的思考
（待人工补充）
```

## 5. 降级策略

- ASR 失败：跳过"ASR 转写"块，用 v2.0 格式输出
- 大模型 API 失败：跳过"AI 总结"块，用 v2.0 格式输出
- 两者都失败：完全降级到 v2.0 格式

## 6. 依赖

- `openai-whisper`：本地 ASR（`pip install openai-whisper`）
- `openai`：大模型 API（`pip install openai`）
- 需要配置：`OPENAI_API_KEY`、`OPENAI_BASE_URL`（兼容 OpenAI 的 API）

## 7. 笔记存放位置

**直接放在运行时脚本所在根目录**（`douyin-notes/源码/`），不再独立到 Documents。
