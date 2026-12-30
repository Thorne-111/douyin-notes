# douyin-notes 独立评审报告（review）

> 日期：2026-12-26 ｜ 评审者：review(trae，非 impl 作者 codex) ｜ 评审对象：分支 Thorne-111/codex-impl(f34860a) + Thorne-111/trae-verify(1b55533, 729d76d)

## 评审方式说明

本次评审由 **trae 以独立评审者身份**完成。**注意**：原定的异构交叉验证（豆包 MCP / WorkBuddy MCP）因当前通道不可用（豆包调试模式芯片确认失败、WorkBuddy 无可用 MCP 接入）未能参与，本报告在"作者不能自审"门禁上由非 codex 作者的 trae 满足；**异构模型交叉验证一项留待通道恢复后补做**。

评审依据：通读 src/ 全部 7 个模块源码 + 复跑 17 项单测 + 端到端四类场景实测结果（见 docs/联调报告.md 与 logs/e2e_report.json）。

## 整体结论：**通过（附 3 条风险与 2 条建议）**

四大验收标准逐条核对，均在代码层与实测中达成。

## 四大验收标准核对

### 1. 解析分享链接，拿到标题/作者/原链接 —— ✅ 通过
- `link_parser.extract_aweme_id`：从标准链/短链/纯文本中**以数字作品ID为唯一事实源**提取，不依赖页面正文猜数字（符合历史经验教训）。
- `fetcher.parse_metadata_from_html`：优先解析内嵌 JSON（`__universal_data_for_rehydration__` 等），DFS 找目标 aweme_id 的 desc/author，**未用全页模糊正则**。
- 实测场景1：title/author/source_url 三字段齐全，source_url 为标准 `https://www.douyin.com/video/<id>`。

### 2. 自动判断重复链接 —— ✅ 通过
- `dedup.is_duplicate`：以 `notes/**/<aweme_id>.md` 文件名扫描判重，跨分类也能识别（同ID 落过任意分类即判重）。
- 实测场景2：同ID 二次传入返回 `duplicate:true`，未写新文件、未覆盖。

### 3. 分类存放，每类自带目录 —— ✅ 通过
- `catalog.refresh_catalog`：自动建 `notes/<分类>/` 并生成 `INDEX.md`（表格列 日期/标题/笔记链接）。
- 实测场景3：AI/INDEX.md 只列 AI、理财/INDEX.md 只列理财，**分类隔离正确**。

### 4. 异常全捕获，不崩溃 —— ✅ 通过
- 错误体系统一（errors.py 的 `error_result` 返回 `{ok:false, error_type, message}`）。
- 每个对外函数最外层都有 try/except，网络层区分 Timeout/HTTPError/RequestException。
- HTTP 层有 requests/urllib **双兜底**（http_client.py），离线环境也能跑。
- 实测场景4a/4b：坏链接返回 `invalid_url`、空输入返回 `invalid_input`，进程均未抛栈崩溃。

## 单测质量

`py -3 -m unittest discover -s tests` → **Ran 17 tests OK**。测试覆盖解析/渲染/去重/目录四类核心逻辑，且用 monkeypatch/临时目录离线运行，不依赖真实网络——设计合理。

## 风险清单（按严重度）

1. **【中】真实联网抓取未验证**：本次元数据用本地 fixture 注入。真实抖音页有反爬/登录墙，`fetch_aweme_metadata` 在真机可能拿到验证页而非内嵌 JSON，导致 `metadata_not_found`。**建议下一迭代做联网实测**，必要时补 Cookie/UA 策略。
2. **【中】短链真实解析成功率未验证**：`v.douyin.com` 真实重定向依赖网络，离线单测用 resolver 注入。真实环境能否稳定从重定向页提取 aweme_id 待验。
3. **【低】笔记"核心要点"为占位**：当前只沉淀元数据，要点靠人工补。若要自动摘要需接大模型接口，属增强项。

## 改进建议

1. **【建议】补一条联网集成测试**：用一条真实可用的抖音链接做冒烟测试，纳入 CI（目前全离线，掩盖了真实抓取的脆弱性）。
2. **【建议】去重可加全局索引文件**：当前靠每次 walk notes/ 判重，笔记量大时性能下降；可维护一个 `notes/.index.json` 记录已生成 aweme_id。

## 门禁备注

- 本报告满足"作者(codex)不能自审"：评审者 trae 与实现者 codex 不同身份。
- **异构模型交叉验证未完成**：豆包/WorkBuddy 通道当前不可用，需在通道恢复后由异构模型复评一次，作为本结论的补充证据。
