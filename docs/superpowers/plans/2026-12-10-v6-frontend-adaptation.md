# AgentFleet v6 前端适配实施计划

> 使用 `executing-plans` 逐项实施。此文件是前端工作的当前入口；旧方案中的 `seq` 排序、按文本确认发送、全量目录请求已由下述公开契约替代，不再作为实现依据。

## 目标与边界

在保留纸感主题、工作台大框架、最近会话侧栏、主题菜单、设置浮层和移动端抽屉的基础上，适配最新原生会话后端。用户应能可靠地创建和选择节点会话、查看完整可分页历史、立即看到发出的消息、恢复未确认请求，并展开真实的工具参数、执行结果及供应商明确上报的思考内容。

本轮开发基线为 `origin/main` 的 `ae1d5f5`（已包含后端 PR198/199）。合并前重新获取并 rebase 最新 main。修改 `web/`、此开发文档以及必需的前端 E2E CI 环境；不修改 Go Hub、节点、数据库、ACP 协议和发布流程。

权威参考：

- [原生会话 API](../../native-session-api.md)
- [后端适配计划](2026-12-10-v6-backend-adaptation.md)
- [系统架构](../../ARCHITECTURE.md)
- [测试入口](../../testing/README.md)

## 已保留的产品设计

先前版本已经实现工作台主题/框架、设置浮层与关闭交互、主助手即时反馈、新建会话/AGY 固定位与轮换组选择、T3 提问/转向/Turn 时间线。本轮不重写这些页面。原有 `fleet.spec.ts` 用例作为回归门禁，不把模拟测试视为真实 Google 授权、供应商调用或线上节点验收。

UI 延续现有 awesome-ui-kit 的 `ToolCallBadge`、`ThinkingBlock`、状态组件与 Tailwind token；不引入新 UI 框架。浏览器只走公开 REST 与一条共享 EventSource。

## 当前公开契约

| 能力 | 契约 | 前端行为 |
| --- | --- | --- |
| 会话目录 | `GET /api/v1/sessions?pagination=cursor&limit=50[&cursor=...]` | 读取 `has_more/next_cursor`；不得混入筛选参数。对已加载页本地筛选，明确统计范围。`archived_count` 是页内值，不冒充全库总量。 |
| 指定会话 | `GET /api/v1/sessions/{id}` | 所选项不在已加载目录时单独读取。404/加载失败显示明确状态，不静默跳到另一会话。 |
| 会话历史 | `GET .../events?limit=100`，历史 `before_cursor`，实时 `after_cursor` | `event.cursor` 是唯一去重身份；`event_id/seq` 可重复。保留服务端页内次序，旧页 prepend，新页 append；禁止按 cursor、seq 或时间重排。 |
| 历史完整性 | `history_gap/cold_source/before_cursor/live_cursor/next_after_cursor` | 实时补页直到 `has_more=false`。410 后重新读取 tail 并显示恢复提示。补读失败保留已显示内容。 |
| 普通消息 | `POST .../messages`，原文、`client_token`、运行参数 | 发请求前保存当前操作员/会话作用域内的 token、原文、附件引用、参数快照。立即显示用户气泡；手动恢复必须完整重放原请求。 |
| 操作回执 | `operation_id/receipt_state/command_id/queue_item_id` | 区分 queued/dispatched/running/dispatch_unknown 与终态。终态重放不会执行新任务。`session-op:{operation_id}` 只用于确认用户气泡，不能代替事件 cursor。 |
| 命令状态 | `GET /api/v1/commands/{id}` 与共享 `command.updated` | 已知 command 用只读查询和 SSE 更新回执；不因页面刷新/断线自动重发 POST，不把旧状态覆盖终态。队列尚未绑定 command 时可手动查询原回执，队列面板继续显示队列状态。 |
| 元数据 | `file_search_available/project/client_version/started_at/ended_at/duration_seconds/capture_quality/evidence` | 类型保留 nullable/unknown；文件检索只看明确 capability。移除会话 `work_dir` 读取，不从 Hub 观察时间推断原生运行时间。 |
| 工具与思考 | `tool_call/tool_update/tool_result`、`call_id`、`arguments/result/status/truncated/omitted_bytes`；`thinking/reasoning_delta` | 同一工具调用合并为可展开卡片，保留参数和更新结果，展示失败及截断提示。只展示服务端明确发送的思考文本。 |

主助手消息仍使用其独立 API 与持久消息契约，不套用节点消息的 token/receipt 保证。

## 实施顺序与代码职责

### 1. 更新计划与 API 类型

- [x] 对照已合入 main 的 HTTP DTO、应用服务、API 文档核实字段与错误语义。
- [x] 更新 `api/types.ts`、`api/client.ts`，新增目录分页/单会话读取/事件 cursor 参数，移除无调用方的全量目录方法。
- [x] 将同一运行参数类型用于发送 API 和本地恢复记录。

### 2. 统一事件合并和分页

- [x] `api/sessionEvents.ts` 只负责按 cursor 合并，保留每页顺序。
- [x] `hooks/useSessionDirectory.ts` 共享无限分页目录；Workspace/AppShell 复用同一数据源。
- [x] `hooks/useSessionHistory.ts` 负责 tail、实时补页、较早历史、410 和失败恢复。
- [x] 较早历史写入与实时补页串行协调；卸载取消请求。刷新失败不清空可见历史。
- [x] `api/sse.ts` 保持唯一连接；合并短时间内事件通知，正在补读时不反复取消请求，完成后继续处理新通知。
- [x] 所选会话在目录外时读取详情；删除旧 `sessions` cache 更新与重复事件合并实现。

### 3. 消息回执恢复

- [x] `sessionMessage.ts` 管理恢复记录格式与回执标签；`SessionPane` 发送前持久化 token/原文/参数。
- [x] 丢失响应、刷新、切换会话后仍能用同一 token 与参数恢复。存储不可用时保留输入、不发送无法恢复的请求。
- [x] 用户气泡按 operation ID 与历史关联；确认后允许下一条消息，同时保留上次回执。
- [x] 已知命令通过 GET/SSE 更新状态；显示运行中、终态和查询失败，忽略明显倒退状态。
- [x] 恢复记录只有收到确认并发送新消息，或用户明确关闭记录时才替换/清除。未知结果不自动重发。

### 4. 工具内容展示

- [x] 合并同 call_id 的调用、更新、结果，保留已有 arguments；支持 completed/failed 状态。
- [x] 显示工具参数、结果、错误与截断提示；支持显式 `reasoning_delta`。
- [x] 复用已有可展开组件与主题，不把协议元数据当作用户消息。

### 5. E2E 回归与合并

- [x] 更新旧目录测试桩为 cursor API。
- [x] 增加 `session-adaptation.spec.ts`，覆盖重复来源 ID、cursor 重复替换、旧页顺序、实时多页、冷热并发、410、失败重建、原请求恢复、回执状态、跨会话隔离与存储失败，以及首屏加载中的 SSE 追赶。
- [x] 完整运行 TypeScript/Vite build、原有用户流程及新增 E2E；26 条全部通过。
- [x] 首轮检查 diff、UTF-8 无 BOM、后端零改动；PR #200 已合入 main。后续修复仍单独 rebase、验证和交付。

## 测试与交付证据

执行命令：

```sh
cd web
npm run build
PLAYWRIGHT_BROWSERS_PATH=/Users/mango/Library/Caches/ms-playwright npm run test:e2e
```

测试使用隔离的真实 Go Hub 承载静态页面；会话分页/故障/命令时序使用受控公开 API 响应和 EventSource。已有流程继续验证首次管理员登录、设置持久化、XSS、浮层、主题、移动导航、主助手、节点创建、AGY 绑定、T3 提问和工作流。2026-12-10 最终本地结果：TypeScript/Vite build 通过，Playwright **26 passed**（原有 15 条 + 新增 11 条）。独立执行旧版事件合并函数，确认相同 `event_id/seq` 的两个不同 cursor 会丢失一条；当前函数保留两条并正确替换相同 cursor。`git diff --check`、16 个修改/新增文件 UTF-8 无 BOM 与前端/文档范围检查通过。回归同时发现并修正原有侧栏折叠按钮随栏宽移动的问题，验收现在等待动画结束再比较坐标；回执 HTTP 迟到不能覆盖 SSE 终态，查询回执不能清空新草稿。Vite 仍有既有大包体提醒（约 961 kB 原始 JS），不据此宣称已完成性能优化。GitHub 首轮 E2E 在 Ubuntu 26.04 安装字体依赖时退出、未执行测试；该 job 已固定 Ubuntu 24.04，保留完整 E2E 门禁。合并与远端 CI 状态以 GitHub PR #200 为准。

## 合并后 Review 根因修复（2026-12-10）

PR #200 的只读审查复现了三项问题。本轮仅修改前端与回归测试，不修改 Hub、节点或数据库：

- **同会话双栏覆盖恢复记录**：待确认请求统一存入既有 QueryClient，按操作员/会话共享；写入读取同步最新状态，首次发送/恢复前抢占 sending 状态，迟到响应及历史确认只更新相同 token。sessionStorage 作为刷新恢复介质，不作为第二份面板状态。仍允许双栏查看同一会话，不限制不同会话独立发送。
- **恢复成功后重复草稿**：原消息和附件持久保存成功后，立即移交待确认气泡并清空输入框。存储失败仍保留草稿且不派发；重试及回执查询完全不修改后续草稿或附件，删除 clearDraft 开关。
- **离线原生历史恢复不了**：空历史且 cold_source=unavailable/history_gap 的有效实时游标不代表历史初始化成功。此状态刷新重新读取 tail；node.updated 只失效尚未恢复的空历史，另保留“重新读取原生历史”手动入口。失败保留旧响应和提示，成功后恢复分页；真实 source gap 继续展示。

新增五条 E2E：同会话双栏同步恢复/不同会话隔离/刷新保留原 token；失败发送及附件移交后原 token 重试，空输入 Enter 不产生新请求；旧回执查询保留新草稿和附件；节点上线恢复原生历史及更早分页；手动重读失败保留缺口及成功后保留真实缺口。三条核心测试在旧实现上分别因单栏恢复记录、重复草稿、历史无法恢复失败，恢复修复后完整 **31 条通过**，TypeScript/Vite build 通过。测试用受控公开 API 验证故障时序，不冒充真实供应商执行。

发布前须重新获取 main 并 rebase，等待相同提交 CI 通过；生产静态文件从最终提交构建，先保留旧资源，再原子替换入口，并逐文件核验本地/服务器/公网 SHA-256。Hub 和节点的版本独立记录，不以旧 Hub version 代替前端发布证明。最终 PR、main 与生产验收证据在交付时补充。

## 后续扩展边界

- 新页面只复用目录 hook 与详情 API，不恢复第二份全量目录 cache。
- 新事件消费必须复用 cursor 合并与历史 hook，不自行按 `event_id/seq` 去重排序。
- 节点普通消息的新参数必须同时进入 `SessionRuntimeOptions` 与本地冻结记录；恢复不能读取当前表单覆盖旧参数。
- 新工具展示在已有卡片内扩展公开 payload；敏感路径、原始协议帧、供应商凭据不得由 UI 拼接或推测。
- 大历史目前按用户操作逐页加载并保留于当前会话缓存；虚拟滚动/内存窗口若成为实际瓶颈，应作为独立有测量依据的任务处理。
- 真实节点执行、Google 授权和生产发布是独立验收；本次本地 E2E 不提供这些保证。
