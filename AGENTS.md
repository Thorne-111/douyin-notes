# AGENTS.md ｜ douyin-notes 多 agent 角色契约

本文件给 codex / claude 读（它们进 worktree 会自动读）。豆包读不到，同一套规矩在 brief 里复述。

## 两层账本（不要越层）

- **主契约层**：`docs/PRD.md` + 项目验收标准，由编排方（Trae）维护。
- **执行层**：AgentHaven 看板 + 各 worktree，管工单/验收项/互审。

**你只负责执行层的一张工单。** 目标和边界看 brief，不要自己推断。

## 角色与可写范围

| 角色 | agent | 可写范围 | 禁止 |
|---|---|---|---|
| planner | trae | `docs/` | 改 src/tests |
| impl | codex | `src/`、`tests/` | 改 docs、动 main 分支 |
| verify | trae | `scripts/`、`logs/` | 改 src |
| review | doubao / workbuddy | `docs/review*.md`（只读为主） | 落盘、commit |

## 硬规矩

1. **只改自己范围内的文件**，越界先在看板 claim 并声明，禁止顺手"优化"范围外的东西。
2. **不 commit 到 main、不 push、不删他人分支**。一次提交只做一件事。
3. 提交信息用中文，格式：`<type>: <做了什么>`（如 `feat: 实现链接解析模块`）。
4. 提交前必须跑 brief 里给的验证命令（`py -3 -m unittest discover -s tests`），全绿才算 done。
5. **author 不能自审**：你做完的工单，评审必须由另一个角色批。
6. 回复格式：结论一句 + 依据 3 条以内 + 你实际跑过的命令，中文 200 字以内。

## 技术要点（来自历史经验，避免重蹈覆辙）

- 抖音短链解析：先从分享文本/短链中**提取作品 ID（数字串）作为唯一事实源**，再拼装标准链接，不要保留 share 域名与 query 参数。
- 字段提取优先走页面内嵌 JSON（aweme/detail 对象），禁止全页模糊正则猜数字。
- 所有网络请求包 try/except，失败返回结构化错误对象而不是抛崩。
