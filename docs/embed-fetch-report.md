# 内嵌抓流验证报告

状态：已通过（2026-12-27）
对应决策：ADR-0002（本机同步执行）、ADR-0003（抓流内嵌，不再 subprocess 调外部脚本）
被测作品：`7693491362343226662`（406.8 秒，与 ASR A/B 同一素材）

## 结论

一次浏览器会话同时拿到元数据、页面文本和音频流地址，再由 ffmpeg 只抽音频，**合计 55.9 秒**；旧链路是两次浏览器启动（63s + 49s = 112s），**省下约 56 秒（-50%）**。

| 指标 | 旧链路 | 内嵌后 | 变化 |
| --- | --- | --- | --- |
| 浏览器会话次数 | 2 | 1 | −1 |
| 浏览器耗时 | 约 112s | 52.2s | −59.8s |
| 抽音频 | 含在第二次 49s 内 | 3.7s（独立 ffmpeg） | 可测可控 |
| 抓取段合计 | 约 112s | 55.9s | **−50%** |
| 外部脚本依赖 | 需要 | 无 | 补丁不再漂在别人仓库里 |
| 失败定位 | 看 stdout 文本 | `fetch_probe` 表 6 条记录 | 可查历史 |

全链路预估（抓取 55.9s + 转写 10.8s + 总结约 5s）≈ **72 秒**，命中 ADR-0003 定的「<75 秒」目标。

## 改了什么

| 位置 | 改动 |
| --- | --- |
| `src/browser_fetcher.py` | `fetch_metadata_via_browser()` 新增 `media_collector` / `cookies` / `media_wait_ms` 三个可选参数；带收集器时启动参数加 `--autoplay-policy=no-user-gesture-required`，并在取文本前调用 `_start_playback()` 触发视频播放 |
| `src/fetch/audio_stream.py` | 新增：`MediaCollector`（挂在 `page.on("response")`）、`pick_audio_url()`（优先级：独立音频轨 > 纯音频类型 > 视频轨 > 兜底）、`build_ffmpeg_cmd()`、`extract_audio()` |
| `src/fetch/session.py` | 新增：`load_cookies()`（yml/json）、`fetch_video_page_and_audio()`（单会话编排 + 探针）、CLI 自测入口 |
| `tests/test_audio_stream.py` | 新增 20 个契约测试（假响应验证拦截规则、真实 ffmpeg 验证抽取、mock 验证单会话编排） |

吸收自上游本地补丁的经验：排除占位 `uuu_` 段、优先 `media-audio`、ffmpeg 带 UA/Referer、`-vn` 不下载视频。

## 两个真实踩到的坑（已固化成测试）

**1. cookie 拼进 ffmpeg 请求头必然失败**

`config.yml` 里有 67 个 cookie，拼成 `Cookie:` 头约 4–5KB，ffmpeg 的 http 协议把请求头读进定长缓冲，直接报：

```
[https @ ...] overlong headers
[in#0 @ ...] Error opening input: Invalid argument
```

返回码 `4294967274`（即 -22 / EINVAL），**看起来像网络问题，实际是请求头超长**。CDN 用的是签名 URL，只带 UA + Referer 就能取到音频，所以现在默认不传 cookie，并在 `build_ffmpeg_cmd()` 里加了 `_MAX_HEADER_BYTES = 3800` 的兜底保护。

**2. `-headers` 对本地文件不合法**

`ffmpeg -headers ... -i 本地文件` 报 `Option headers not found`。因此请求头只在 `http(s)` 源上附加——这样「拿本地音频复跑抓流链路」也成立，契约测试才能不碰网络。

## 探针样例（本次实跑写入的 6 条）

| strategy | ok | http | bytes | 说明 |
| --- | --- | --- | --- | --- |
| media_audio | ✅ | 206 | 1784 | 被采用（真正的独立音频轨） |
| media_video | ❌ | 206 | 1749 | 未采用 |
| audio_content_type | ❌ | 206 | 199164 | 未采用 |
| fallback × 2 | ❌ | 200 | 206845 / 226971 | 未采用（疑似封面/预加载） |
| ffmpeg | ✅ | — | 6510228 | 抽出 6.5MB mp3 |

抖音再改版时，先看这张表就能分清是「一个媒体响应都没拦到」（拦截规则失效）还是「拦到了但 ffmpeg/转写挂了」。

## 音频完整性

抽出文件 `logs/fetch/7693491362343226662.mp3`：**406.8 秒 / 44100Hz / 双声道 / 6.5MB**，与 ASR A/B 用的 `logs/asr-ab/audio.wav`（406.8s）完全一致，说明抽的是完整音轨而不是某一段分片。

## 复现

```powershell
cd <项目根目录>
py -3 -m src.fetch.session 7693491362343226662 `
  --cookies "<抖音 cookies.yml 路径>" `
  --ffmpeg "<ffmpeg.exe 路径>" `
  --out-dir logs\fetch
```

## 剩余风险

1. **依赖自动播放**：现在靠 `--autoplay-policy=no-user-gesture-required` + `video.play()`。若抖音改成必须真实点击播放，`_start_playback()` 要改用 `page.mouse.click` 点播放器，否则拦不到音频流（届时探针会连续 `ok=false`，一眼可见）。
2. **`media-audio` 缺失时回退视频轨**：ffmpeg `-vn` 对纯视频轨会输出空文件，`extract_audio()` 会用「输出为空文件」报错并写探针，任务按降级处理而不是崩。
3. **cookie 过期**：浏览器会话仍会成功打开页面、能取到元数据，但可能拦不到音频流。这种「元数据成功 + 音频失败」的组合在探针里是可区分的，后续接 `GET /api/health` 的 `last_transcript_ok_at` 一起看。
