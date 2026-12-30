# douyin-notes v3.1 PRD：视频地址抓取增强

## 背景

v3.0 已实现 ASR + 大模型总结的完整链路，但实测发现 `fetcher.py` 没抓到视频的真实 URL，导致 ASR 跳过、降级为 v2.0。

日志关键行：
```
[WARNING] 未取得视频地址，跳过 ASR 并降级为 v2.0
```

## 目标

让 `fetcher.py` 能抓取抖音视频的真实播放地址（视频流 URL），传给 ASR 模块转写。

## 范围

| 项 | 说明 |
|---|---|
| **改动** | `src/fetcher.py` 新增视频地址抓取逻辑 |
| **不改** | ASR 模块、总结模块、note_writer |
| **依赖** | 无新增（用 Playwright 真机抓取） |

## 验收标准

1. **fetcher.py 返回的 metadata 包含 `video_url` 字段**（非空字符串）
2. **用真实抖音链接测试**（如 `https://v.douyin.com/gA48MIB-hr0/`），能拿到视频地址
3. **ASR 模块能基于 video_url 转写**，不再跳过
4. **单测全绿**（新增视频地址抓取的 mock 测试）

## 技术方案

抖音视频地址一般在以下位置之一：
1. 页面 `__INITIAL_STATE__` 里的 `video.play_addr`
2. `<video>` 标签的 `src` 属性
3. 网络请求拦截（`https://*.douyin.com/aweme/v1/play/`）

用 Playwright 真机打开页面后，从这些位置提取真实 URL。

## 降级策略

如果抓不到视频地址，保持当前行为（降级 v2.0），但在日志里明确记录原因。
