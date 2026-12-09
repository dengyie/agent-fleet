# Agent Fleet v6 Frontend Adaptation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在当前 Agent Fleet v6.4.2 的 React 前端上恢复此前验证有效的工作台框架、主页视觉主题和设置浮层体验，并补齐 AGF 会话创建、节点与 AGY 账号选择、发送后即时反馈及 SSE 实时内容的闭环。

**Architecture:** 以旧版工作台的视觉与交互资产为设计参考，在 v6 的 React Router、AppShell、Tailwind 组件和公开 Go API 上重建，不复制旧版静态 HTML/DOM 服务层。浏览器只依赖 `web/src/api/client.ts` 的类型化 REST API 与 `web/src/api/sse.ts` 的单一 EventSource；Workspace 负责路由和选择状态，窄职责会话组件负责表单、乐观消息、运行状态和恢复；服务端响应与 SSE 事件是权威状态，前端暂存状态通过稳定标识去重并在失败时显式保留。

**Tech Stack:** Go Hub v6.4.2；React 19、TypeScript、Vite 6、React Router 7、TanStack Query 5、原生 EventSource、Playwright；样式沿用仓库现有 Tailwind/CSS 和 `web/src/components/ui/` 组件，不增加运行时依赖。

## Global Constraints

- 本计划依据 `origin/main` commit `0f1fae5b8c66bc06499dc65b3b7e61811a246292`（2026-12-08，v6.4.2）制定；实现前先同步并重新核对 HEAD 与接口。
- 视觉参考来自旧前端源码 `codex/agf-frontend-feedback` 的 `frontend/index.html`、`frontend/assets/styles/{tokens,shell,settings,features,page-polish}.css`、`frontend/assets/views/{fleet,settings}.js`（核验版本 `77803080e0ec24e1091f4ba04d5f50ba68439d8d`）。这些文件只用于提取布局、色板、状态表达和交互细节；不复制旧版 API、身份模型、DOM 事件总线或旧页面路由。
- 只改 `web/` 前端和必要的前端 E2E；如发现服务端契约不足，记录具体缺口并另行提出后端需求，不在本计划中改 Go Hub。
- `web/src/api/client.ts` 是 REST 边界，`web/src/api/sse.ts` 是 SSE 边界；UI 不得自行拼接未在 API client 声明的 endpoint，也不得为同一业务再创建第二条 EventSource。
- 保留后端已定义的状态和幂等语义；不得因 UI 增加项目级执行次数、重试次数或隐藏失败的限制。
- SSE 到达顺序可能与 REST 响应、查询失效后的历史快照交错；消息与工具必须可去重，错误恢复不得静默丢弃已输入文本。
- 节点、引擎、项目、AGY slot/group 的选项来自节点实时 telemetry；不得在浏览器伪造节点、账号、额度、轮换状态。
- AGY `account_slot: 1..10` 表示固定账号位，`account_slot: 0` 配合 `rotation_group` 表示组内轮换；最新后端默认将 slot 1–10 加入 `default` 组，但前端仍以节点上报的分组状态为准。
- 所有新增或修改的代码、测试和文档为 UTF-8 无 BOM；不重写与本任务无关的巨型页面，不做纯风格重构。
- 每个任务完成后运行该任务的针对性验证；合并前运行 `npm run build` 和 `npm run test:e2e`，失败时不得将计划标记为已验收。
- 既有视觉不因功能接入而被删掉：工作台大框架、最近会话优先侧栏、主页温暖的纸感主题、右上角单图标三态主题菜单、浮层设置页和遮罩/Esc 关闭属于本轮验收范围。
- 不逐屏复制旧 HTML/CSS。先提取 token、构图和明确的交互合同，再映射到 React 组件；继续使用当前路由、TanStack Query、REST client、共享 SSE 和当前 `web/src/components/ui/`。

---

## 1. 当前 v6 前端与服务端契约

前端入口是 `web/src/main.tsx` → `web/src/App.tsx` → `web/src/layout/AppShell.tsx`。`AppShell` 挂载唯一共享 SSE hook，路由由 React Router 管理。Workspace 页面由 `web/src/pages/WorkspacePage.tsx` 编排侧栏、主助手和远程 Agent 会话；工作台的复杂界面分别在 `HubAssistantPane.tsx`、`SessionPane.tsx`、`NewSessionModal.tsx`。

| 能力 | 当前公开契约 | 前端责任 |
| --- | --- | --- |
| 登录态 | `GET /api/v1/auth/me`；API 请求使用 `credentials: include` | 由 `App.tsx` 决定登录页或主壳；会话/节点请求错误不能被转换成“未登录” |
| 节点与能力 | `GET /api/v1/nodes` → `NodeRecord[]`，含 `status`、OS、`telemetry.engines`、projects、`agy_slots` | 展示节点在线状态、引擎探测状态、项目来源与刷新/空/错误态；不要把离线节点呈现为在线可执行 |
| 新建节点会话 | `POST /api/v1/sessions`，请求 `node_id`、`engine`，可选 `project/title/prompt/use_worktree/account_slot/rotation_group/model/effort/mode`；返回 `{session, command_id?}` | 创建成功后立刻切换到会话并展示启动中；`command_id` 只说明控制命令已创建/派发，不代表 Agent 已完成响应 |
| 节点会话发送 | `POST /api/v1/sessions/{id}/messages`，正文 `text/client_token`，可带运行参数；返回状态、`command_id` 或 `queued_item` | 先显示用户输入；区分发送中、已排队、已派发、失败；利用已有 `client_token` 处理重复请求 |
| 会话事件 | `GET /api/v1/sessions/{id}/events?limit=&before_seq=&after_seq=`；共享 SSE 事件 `session.event`，payload 包含 `event_id/session_id/seq/kind/payload/emitted_at` | 对事件按 `event_id`（或 `seq`）去重并排序；离线/断流时可从 REST 快照恢复 |
| Hub 主助手 | `POST /api/v1/assistant/sessions`；`POST /api/v1/assistant/sessions/{id}/messages` 接受 `prompt`/`model_id`，响应包含用户/助手消息及 usage | 主助手 REST 请求在服务端 Chat 完成后才返回；在请求开始即插入用户气泡，依靠共享 SSE `assistant.event` 显示 thinking、delta、tool_call、tool_result |
| 主助手持久消息 | `GET /api/v1/assistant/sessions/{id}/messages` → 已存消息 | 持久消息是刷新/恢复后的基线；不能只靠本地 stream state 维护最终记录 |
| 实时通道 | `GET /api/v1/stream`，共享 EventSource；支持事件过滤及 Last-Event-ID 回放，当前 UI hook处理节点、会话、队列、审批、助手、工作流、Muse、服务和告警事件 | 保留单一连接和现有事件订阅出口；监听处理要可卸载，不在面板挂载时额外创建长期连接 |

## 2. 代码职责与建议边界

| 文件 | 当前职责 | 本计划涉及内容 |
| --- | --- | --- |
| `web/src/pages/WorkspacePage.tsx` | 会话列表、主助手/节点模式、选中会话与新建弹窗编排 | 只维护导航/选中态；接收创建回调后立即更新 query/cache 与 URL，不加入业务 API 细节 |
| `web/src/components/workspace/NewSessionModal.tsx` | 节点、项目、引擎、AGY slot/group、运行选项和首条 prompt 表单 | 修正节点/telemetry 变化时的选择一致性和 disabled/loading/error 状态；保留已有 API payload |
| `web/src/components/workspace/SessionPane.tsx` | 远端会话历史、SSE、发送、队列、停止、审批、Diff 和附件 | 添加与服务端事件可合并的乐观用户事件与失败恢复；不把整个大组件在本轮全面重写 |
| `web/src/components/workspace/HubAssistantPane.tsx` | 主助手会话、消息、thinking/tool 轨迹和附件 | 首次发送也立即产生用户气泡；显式显示工具运行状态和失败；SSE 完成后与持久消息合并 |
| `web/src/layout/AppShell.tsx` | 当前应用框架、外层侧栏、全局菜单和 SSE 生命周期 | 恢复旧版主框架的最近会话优先层级、Footer 常用设置/账号入口、单按钮主题菜单和一致的侧栏动效；SSE 生命周期仍由本壳控制 |
| `web/src/App.tsx` | 登录后各页面路由 | 采用 React Router background-location 模式，使 `/settings` 可作为当前页面上方浮层；直接打开设置 URL 时提供可关闭的工作台底层与正确返回行为 |
| `web/src/pages/SettingsPage.tsx` | v6 现有设置业务与 tab/query state | 保留设置表单和 API 行为，只调整为 modal 内容容器；按 query tab 直达具体设置并在切 tab 时不丢未提交表单 |
| `web/src/pages/FleetPage.tsx` | v6 节点与监控信息 | 把旧首页清晰的“系统总体状态 → 在线/节点/Agent 指标 → 节点列表 → 次级详情”视觉层级映射到真实 v6 数据，不引入旧数据字段 |
| `web/src/components/ui/ThemeToggle.tsx` | 当前三按钮浅/深/自动主题应用逻辑 | 提取可复用的主题读取/应用逻辑，壳层只展示当前主题 icon；点击后弹出 light/dark/auto 单选菜单 |
| `web/src/index.css` | Tailwind base 和全局滚动条 | 加入语义化 Fleet 色彩/token 层，让壳、设置浮层和首页主题统一，保留 dark mode 与 reduced-motion |
| `web/src/api/client.ts` | 类型化 REST client 和 API 错误 | 仅在契约确有缺失时添加最小方法/类型；复用 `ApiError` 里的 status/code |
| `web/src/api/sse.ts` | 唯一共享 EventSource 与 Query cache 更新 | 只修复可复现的事件识别/缓存对齐问题；保持关闭清理和跨页面共享 |
| `web/src/api/types.ts` | 服务端 DTO/事件类型 | 补齐缺失的明确字段类型；避免 `any` 和复制另一份 API model |
| `web/e2e/fleet.spec.ts` | 当前 6 条 Playwright 页面流程和错误/XSS 检查 | 增加新建会话、AGY 选择及实时消息行为回归，断言用户实际看到的内容与状态 |
| `web/e2e/hub-server.mjs` | 为 E2E 构建并运行隔离的本地 Go Hub | 除非测试需要证明真实后端 REST 契约，否则不加生产专用测试端点、不放宽认证 |

当前确证的行为缺口：`HubAssistantPane` 的 `onMutate` 只清错误，没有立即将用户消息放入消息列表；第一次发送要先创建主助手 session，然后等待同步的发送请求完成，持久列表刷新通常发生在 SSE 完成事件或 REST 成功后。因此慢模型/工具调用期间用户输入可能不可见，首次会话也缺少“消息已接收、处理中”的即时确认。节点会话通过 SSE/快照展示用户事件，但当前 `sendMutation` 没有乐观消息，UI 仍依赖 API 返回或 SSE/查询刷新才呈现输入。E2E 覆盖页面打开、表单开关、移动抽屉、设置持久化和 XSS，但没有覆盖成功创建远端会话、发出首条消息、接收流事件及失败恢复的闭环。

视觉差异也已核实：旧 shell 的最近会话区在主导航上方，低频 Workspace 导航在下方，设置/账号以底部图标入口呈现；浅色 token 使用暖白/橄榄绿/陶土色，暗色用低饱和森林绿；主题按钮固定在右上且点击打开浅色/深色/自动菜单。旧 Settings 用原生 `dialog.showModal()` 保留底层页面，半透明模糊遮罩、过渡动画、Esc/点背景关闭并保护对话框内部交互。当前 v6 则是冷调 zinc/indigo、主题控件直接显示三枚按钮、`/settings` 替换当前路由页面；这解释了“好设计在重构后消失”的落差。本轮恢复这些视觉/交互合同，但保留 v6 产品导航、React 状态和 Go API。

## 3. 开发顺序与实施任务

### Task 1：恢复主框架、色彩主题和全局导航

**Files:**
- Modify: `web/src/layout/AppShell.tsx`
- Modify: `web/src/components/workspace/SessionSidebar.tsx`
- Modify: `web/src/components/ui/ThemeToggle.tsx`
- Modify: `web/src/index.css`
- Test: `web/e2e/fleet.spec.ts`

**Design mapping:**
- 从 `77803080` 的 `frontend/index.html`/`shell.css` 恢复“品牌与新建 → 最近会话 → 低频工作空间导航 → 底部设置/账号”布局；在 v6 保留现有 Workspace/Workflows/Fleet/Muse 页面和侧栏折叠能力。
- 从 `tokens.css` 取暖白、石墨文字、橄榄绿主动作与陶土色链接的 light palette，并以暗色对应色实现 dark palette；不把旧全局 CSS 整页搬进 Tailwind 工程。
- 右上主题只显示一个当前状态图标，点击菜单给出浅色、深色、自动三项；持久化 key 固定沿用 `agent-fleet-theme`，自动模式同时监听 `prefers-color-scheme` 变化。
- 侧栏收放继续使用有时长的宽度/位移过渡；为 `prefers-reduced-motion` 提供无动画实现。移动端使用 drawer 和点击遮罩关闭。

- [ ] 在 E2E 断言侧栏最近会话、导航、设置入口和账号入口的顺序/可达性，覆盖 1280px 与 390px。
- [ ] 实现主题触发器：aria-label 体现当前主题，菜单使用 radio menu item 语义，选择后关闭菜单并更新 `document.documentElement` 与 storage。
- [ ] 将散落的外层 zinc/indigo utility 替换为语义 token 类/变量，只改壳、设置浮层、主页涉及的表面，不批量重写所有页面。
- [ ] 验证自动主题在 `matchMedia` 变化时更新解析后的主题，用户选择的 light/dark 不被系统事件覆盖。
- [ ] 检查 `prefers-reduced-motion`、键盘菜单操作、侧栏收放和移动 drawer 遮罩关闭。

### Task 2：恢复简明首页层级与设置玻璃浮层

**Files:**
- Modify: `web/src/App.tsx`
- Modify: `web/src/pages/WorkspacePage.tsx`
- Modify: `web/src/pages/FleetPage.tsx`
- Modify: `web/src/pages/SettingsPage.tsx`
- Modify: `web/src/index.css`
- Test: `web/e2e/fleet.spec.ts`

**Interfaces:**
- Workspace/Fleet/Workflows/Muse 现有 REST 依赖保持原样。设置路由 state 使用 `backgroundLocation`；通过侧栏、页头或 `navigate("/settings?tab=...", { state: { backgroundLocation: location } })` 进入时底层页面保持挂载。
- 直接加载 `/settings?tab=models` 时，底层使用 `/workspace`，关闭回 `/workspace`；由应用内页面打开时，关闭回原 location，且浏览器 Back/Forward 与 Escape 一致。
- 设置浮层使用原生 `dialog` focus trap 和 React 生命周期；背景点击仅在 pointerdown 与 pointerup 都落在 backdrop 且位移小于阈值时关闭，内部滚动/选择文字不关闭。

- [ ] E2E 覆盖从 `/fleet` 打开设置后 URL 变为 `/settings`、底层 `/fleet` 仍存在，关 X、Esc、backdrop 后返回同一页面和滚动上下文。
- [ ] E2E 覆盖 backdrop 上拖动到 dialog 内、dialog 内拖到 backdrop、设置内容滚动等操作不会误关；外部点击则关闭。
- [ ] 实现背景路由渲染与直接路由 fallback；设置 section/query 参数变更不得创建重复 history 项或丢弃编辑状态。
- [ ] 使用旧版 `dialog` 的轻玻璃材质、边框、背景 blur、短进入/退出动画和手机近全屏比例；动效尊重 reduced-motion，层级不盖过确认/审批二级对话框。
- [ ] 将 `/fleet` 的首屏调整为旧 overview 的层级：总体健康结论、在线/登记节点/活跃 Agent 计数、节点清单和折叠次级信息；只用 v6 `nodes`、`services` 等公开数据，缺失 telemetry 明示未知，不推导为健康。
- [ ] 保留设置 API mutation、tab deep-link、权限过滤和 query cache；已有设置 E2E 全部继续通过。

### Task 3：定义消息合并规则并补齐会话状态类型

**Files:**
- Modify: `web/src/api/types.ts`
- Modify: `web/src/components/workspace/SessionPane.tsx`
- Create: `web/src/components/workspace/sessionEvents.ts`
- Test: `web/e2e/fleet.spec.ts`

**Interfaces:**
- `mergeSessionEvents(existing: TranscriptEvent[], incoming: TranscriptEvent[]): TranscriptEvent[]` 按 `event_id` 去重，缺少稳定 id 时按 `session_id + seq` 去重，并按 `seq`、`emitted_at` 排序。
- 前端 pending 用户事件使用本地临时 id 与 `kind: "user_message"` 的渲染形态，并记录发送前该会话的最大已知 `seq`。当前 Go handler 的事件 payload 只有 `{text}`，没有回传 `client_token`；本 UI 同一会话只允许一个未确认的发送，因此用“`seq` 大于发送前水位 + `kind=user_message` + 文本相同 + 唯一未确认项”替换临时事件。若未来开放同会话并发发送，需先补充 server echo 的 client token，再解除单飞约束。
- 节点会话的失败状态必须保留原文和同一 `client_token`；网络超时可能发生在服务端已接受请求之后，用户手动重试必须复用该 token 以复用服务端幂等结果。只有用户编辑成一条新的节点会话消息时才生成新 token。主助手 API 当前没有接受幂等 token；主助手失败时只保留原输入并明确显示结果可能未确认，禁止自动重发或在 UI 中声称重试必定去重，若要提供可安全重试按钮需后端先扩展契约。

- [ ] 从 `SessionPane` 当前事件类型和服务端 `appendUserMessageEvent` 确认用户事件为 `kind: "user_message"`、payload `{text}`，且其事件无 `client_token`；在 `sessionEvents.ts` 定义事件合并函数。
- [ ] 用 Playwright controlled `EventSource` fixture 明确按测试步骤 dispatch `session.event`，并用真实 `/events` REST fixture 回放同一事件；断言同一用户消息只显示一次且顺序稳定。
- [ ] 实现合并函数并在收到 SSE 和加载 REST 历史时统一使用；不在组件内各写一套去重逻辑。
- [ ] 为 pending、确认、排队、失败四种 UI 状态增加清晰可访问的文本/按钮名；队列状态来源于 `queued_item`，不能错误显示成已执行。重试沿用该条消息的 `client_token`。
- [ ] 执行 `cd web && npm run build` 与目标 E2E，确认 TypeScript 和 DOM 行为通过。

### Task 4：修复节点会话创建与首次交互反馈

**Files:**
- Modify: `web/src/pages/WorkspacePage.tsx`
- Modify: `web/src/components/workspace/NewSessionModal.tsx`
- Modify: `web/src/components/workspace/SessionPane.tsx`
- Modify: `web/src/api/client.ts`（仅当需导出请求类型/返回状态字段）
- Test: `web/e2e/fleet.spec.ts`

**Interfaces:**
- 新建成功回调沿用现有 `onCreated(sessionId)`，回调前把返回的 `session` upsert 到 `queryClient` 的 `sessions` cache，并把 `?session=<id>` 设为当前会话，避免等待列表轮询后再进入页面。
- 当表单含 `prompt`，session response 含可选 `command_id`；UI 进入新会话后显示该用户 prompt 和“正在连接节点/启动 Agent”，之后由 `session.event` / `command.updated` 更新为执行状态。
- 当没有 `prompt`，进入空会话并聚焦输入区；创建失败时弹窗保持打开、字段不清空并给出错误。

- [ ] 用 E2E 覆盖从新建弹窗选择在线节点、检测到的引擎、项目并输入首条消息，确认 modal 提交后立即导航至新 session。
- [ ] 把 session API 返回的实体写入 query cache，再切换 URL 和侧栏选中态；处理列表暂时尚未包含该 session 的竞态。
- [ ] 按节点实时 telemetry 派生可选 engine/project/agy slots；切换节点后校验已选 project/slot/group 是否仍有效，不可用时清除或选择首个真实可用项。
- [ ] 对离线节点显示明确状态和派发会暂缓的反馈；不自行删除离线节点，也不把离线能力伪装成在线。若 backend 对 offline create 的实际队列语义不明确，先以 Go handler 为准并在文档记为待确认。
- [ ] 在 API 失败时保留所有表单输入并允许修正/重试；避免 `onError` 和关闭按钮丢失首条 prompt。
- [ ] 验证固定 slot 请求发送 `account_slot: 1..10`；分组轮换发送 `account_slot: 0` 和所选 `rotation_group`，其他引擎不发送 AGY 字段。

### Task 5：主助手乐观消息与 SSE/REST 收敛

**Files:**
- Modify: `web/src/components/workspace/HubAssistantPane.tsx`
- Modify: `web/src/api/types.ts`（需要区分本地 pending 和持久 AssistantMessage 时）
- Modify: `web/src/api/sse.ts`（只在发现事件缓存识别错误时）
- Test: `web/e2e/fleet.spec.ts`

**Interfaces:**
- `createAssistantSession` 仍用于首轮发送；收到 session id 后先选中并打开会话，再发 `sendAssistantMessage`。用户消息必须在创建/发送网络往返开始时显示，失败时保留且标示“发送失败”。
- 活跃流按 session id 隔离；`assistant_delta`、`thinking`、`tool_call`、`tool_result` 只修改当前对应 session 的 stream state。
- `assistant_message`/`error` SSE 触发持久列表重取；REST 成功响应中的用户/助手消息作为最终快照。正在输入的临时 UI 不覆盖已持久化 message id，也不在历史中重复出现。

- [ ] E2E 用受控 REST 响应模拟慢速 assistant 请求，断言 POST 尚未完成时用户输入已在对话栏可见，并且状态显示“正在处理”。用 controlled `EventSource` fixture 等发送请求开始后，再 dispatch 包含目标 session id 的事件。
- [ ] 让模拟 SSE 按序推送 thinking 和 delta，再推工具调用/结果及终态；断言 thinking、工具名、工具结果和最终文本分别可见。
- [ ] 对首次对话覆盖“session create 成功、send 失败”；session 仍保持可见，原 prompt 可重试，不应创建重复空 session。
- [ ] 对现有会话覆盖 REST 失败和 SSE 先于 REST 成功两种时序；避免重复用户气泡、清空未确认内容或把已完成响应还原成 loading。网络失败后再次请求必须带原 client token，断言服务端只保留一条用户事件/命令。
- [ ] 完成时清理临时消息并按服务端 message id 与持久缓存合并；发送失败时不清除文本/附件，重试动作明确且由用户触发。

### Task 6：落实 v6.4.2 的节点能力与 AGY 默认轮换体验

**Files:**
- Modify: `web/src/components/workspace/NewSessionModal.tsx`
- Modify: `web/src/components/agy/agyUtils.ts`
- Modify: `web/src/components/fleet/FleetPage.tsx`（只有新建表单需要复用/修正既有 node capability UI 时）
- Test: `web/e2e/fleet.spec.ts`

- [ ] 验证节点状态与 telemetry 更新后，新建表单不保留已消失的 engine、project、slot 或 rotation group。
- [ ] 有可用 AGY telemetry 时优先展示后端报告的 `default` 组，但只有实际存在于 `agy_slots[].rotation_group` 的组才能提交；没有遥测时显示 loading/unknown，而不是虚构 10 个已登录账号。
- [ ] 固定槽位选择允许用户明确选择 #1–#10，并可识别未登录/未检测/额度缺失等状态；是否允许启动未登录槽位由现有后端校验和用户明确操作决定，不做静默替换。
- [ ] 为固定 slot 与 group 轮换各加 API payload 断言，覆盖 default opt-out 后没有 default 组、其他自定义组存在的情形。
- [ ] 检查不同 engine 对 model/effort/mode 的实际可用性；若当前 UI 允许所有引擎填写这些值，按后端已支持的实际契约决定是否做轻提示，不新增推测性的 schema。

### Task 7：补齐真实用户路径 E2E 与回归门禁

**Files:**
- Modify: `web/e2e/fleet.spec.ts`
- Modify: `web/e2e/hub-server.mjs`（仅当真实服务端流程必须提供可复用的隔离测试配置）

- [ ] 增加主助手即时反馈、SSE 事件渲染与失败重试的用户路径测试。
- [ ] 增加新建 Agent 会话、节点/项目/引擎/AGY 选择、首条消息和 command/SSE 状态闭环测试。
- [ ] 增加错误边界：节点列表为空、节点离线或 telemetry 暂缺、selected node 被删除/离线、session 创建 4xx、消息请求网络失败、SSE 断连后 REST 快照补回。
- [ ] 保留现有 XSS、设置持久化、桌面/移动端抽屉用例；新测试不得依赖生产账号、真实 VM、模型 API key 或真实 Google 登录。
- [ ] 完成 `cd web && npm ci --no-audit --no-fund && npm run build && npm run test:e2e`；当前 `.github/workflows/ci.yml` 已有 `frontend-build` 和 `playwright-e2e` jobs，确认新增用例在现有 Playwright job 执行，不改无关 CI 配置。

### Task 8：按业务边界拆分易变的 UI 组件并复核可维护性

**Files:**
- Modify: `web/src/components/workspace/HubAssistantPane.tsx`
- Modify: `web/src/components/workspace/SessionPane.tsx`
- Create only if implementation proves a stable boundary: `web/src/components/workspace/AssistantMessageList.tsx`, `web/src/components/workspace/SessionTranscript.tsx` 或 `web/src/hooks/useAssistantConversation.ts`

- [ ] 完成功能闭环后，用职责边界拆分渲染/交互；状态转换留在对应 hook 或 pane，不将 API 请求塞入纯展示组件。
- [ ] 只提取本轮新增且可独立验证的消息列表、活动工具步骤或乐观状态协调，不在本任务拆分 Settings/Fleet/Muse/Workflows 等无关大型页面。
- [ ] 用之前的 E2E 通过结果证明拆分行为等价；不增加仅包装单个函数的抽象层。
- [ ] 运行 `npm run build`、`npm run test:e2e` 和 `git diff --check`，检查变更无 BOM 与无重复 SSE 连接。

## 4. 验收标准

1. 新建 Agent 会话时，用户提交后首先进入已创建的会话；若提交首条 prompt，用户文本先显示，节点启动/执行状态可见，模型尚未完成时页面不空白。
2. 主助手首次对话与续聊均在等待模型响应时显示用户消息；thinking、文本 delta、工具名称、参数/结果及错误反馈通过已有 SSE 流展示，结果完成后持久记录只出现一份。
3. 请求失败时原始文本和附件仍可恢复；用户可以明确重试，成功确认过的 command 不因界面重渲染而自动重复发送。
4. 节点、engine、项目、AGY slot 和 rotation group 选择与当前节点 telemetry 一致；固定账号位与轮换组 payload 可被 E2E 验证，default 组仅在后端数据存在时显示。
5. 切换会话、SSE 断开/重连、REST 快照刷新不会串流到别的会话，也不会重复消息或静默丢失消息。
6. 全部 Playwright 新增用例在隔离 Hub 中通过；桌面 1280px 和移动 390px 工作台布局可操作，console/page error 为零。
7. TypeScript 构建与全套现有 E2E 通过；CI 实际执行对应门禁。真实 Google 授权、真实模型调用和生产部署不属于本计划本地验收。

## 5. 建议的最小交付路径

按 Task 1 → Task 2 → Task 3 → Task 4 → Task 5 → Task 6 → Task 7 实施；Task 8 仅在前七项通过后执行。第一轮不改 API 契约、不引入新的前端状态管理库，也不重写整页。交付边界是找回用户认可的整体框架/主页主题/设置浮层，并形成可靠创建/进入会话、即时呈现输入、实时观察 agent/assistant 运行且失败后可恢复的前端闭环。

## 6. 实施前必须重新核对的风险

- 如果节点 session event 的用户输入 payload 不携带 `client_token`，乐观事件与服务端事件的严格关联信息不足。开始实现时先读取 `appendUserMessageEvent` 及 transcript DTO；如果无法通过 `event_id/seq` 或可验证的同轮关联无歧义去重，提出最小后端契约补充需求，不用“按文本永远匹配”的脆弱猜测。
- Hub Assistant 的 REST send 是同步等待最终 Chat 结果，但 SSE 在模型/工具执行期间连续发布事件；断线回放只对共享 broker 保留窗口内的 SSE 事件有效。重连后仍以消息历史 API 为持久事实，不能把 SSE 当永久消息库。
- 浏览器 EventSource 不能像 fetch 一样由应用自由设置 `Last-Event-ID` 请求头；当前 SSE hook 由浏览器自动管理连接重连，若要主动按 session/topic 过滤或显式回放，需先验证浏览器限制与 Hub query 契约，不在无需求情况下额外复制连接。
- 生产在线节点/模型状态必须由实际 telemetry 和服务端响应驱动；mock E2E 验证交互语义，不可被描述成真实 VM、供应商或生产部署验收。

---

## 2026-12-10 执行进度

本轮已从 `origin/main` 的 v6.4.2 基线开始实现，不只是重写计划：

- 已恢复应用壳的暖色 token、最近会话栏的纸感表面、右上单图标浅/深/自动主题菜单、底部设置/账号图标入口、统一浮层设置页、Fleet 运行概览卡片。
- 已补上背景路由：打开设置时工作台/Fleet 保持挂载；tab query 改变保留原背景位置；关闭按钮、Esc、遮罩、浏览器 Back/Forward 和直达 `/settings` 均有 E2E 覆盖。
- 主助手提交时增加本地 pending 消息；节点会话提交时立即显示发送气泡，失败后可用相同 `client_token` 重试，收到事件快照后与真实消息合并。
- 浏览器端未引入新的 API、状态库或第二条 SSE；部署/真实模型请求/Google 授权不属于当前验证范围。

仍须执行后续任务：新建节点会话的端到端表单闭环、节点 telemetry 改变下 AGY 固定位/轮换组选择一致性、可控 SSE fixture 与完整发送失败/重试回归、跨会话并行边界审查，以及最终全量前端 E2E。它们在验证完成前不标记为已实现。

## 方案深度 Review

- **P1 — 主助手首次发送的 pending 状态没有 session id。** 原方案只说 mutation 一开始显示用户消息，首次发送时后端 session 仍在创建中。修订后要求先在本地显示以 client draft id 标记的消息，不依赖 session id；session create 成功后绑定真实 id，创建失败保留 draft 与文本。
- **P1 — 节点消息和主助手消息的幂等契约不同。** 节点消息接受 `client_token`，其手动重试沿用同 token；主助手消息 API 当前不接收 token，不能宣称同样的重试保证。修订为主助手只显示 pending/失败和保留输入，不自动重发；需要安全重试时先由后端提供幂等字段。
- **P2 — 旧设计要求原方案未覆盖。** 新增 Task 1/2，明确历史来源、要恢复的具体交互和验收，不要求回滚 v6，也不复制旧前后端架构。
- **P2 — 设置 modal 的路由/历史状态和误触关闭风险。** 新增 background-location 行为与 pointerdown/up 合同、direct-link fallback、Esc/Back/Forward 和二级对话框验收。
- **P2 — SSE 测试方案以前依赖难以控制的 HTTP EventSource 分块时序。** 改为受控 EventSource 测试 fixture，并保留真实 Hub REST/E2E 用例验证 API 契约；避免增加仅供生产暴露的测试端点。
- **P2 — 新建会话表单会根据异步 node telemetry 改变选项。** 原方案要求检查选择一致性，但未明确切换节点或刷新中保留用户选择的规则；Task 6 需仅在被选项变成无效时重置，并通过 E2E 锁定，不能因普通 SSE 刷新清除有效的 slot/group。
- **P3 — 当前巨型设置/工作台文件拆分容易扩大 scope。** Task 8 后置且仅抽本轮新增的稳定职责；不把视觉恢复当借口大规模重写 Settings/Fleet/Muse/Workflows。

**评审结论：** 修订方案与 v6 前后端边界相符，可以按上述顺序开发。首轮验收先恢复 UI 设计，再完成会话/反馈闭环；只有当服务端事件无法用 `seq + 单飞发送 + 文本` 唯一协调时，才单独提出 API 契约变更。

## 自审

- 目标覆盖：旧工作台大框架、暖色首页主题、右上单图标主题菜单、设置玻璃浮层、会话创建、节点/项目/引擎选择、AGY slot/group、主助手与节点会话即时反馈、thinking/tool SSE、错误恢复、性能/结构边界、E2E 门禁均对应到上述任务。
- 边界覆盖：最新 main 的 REST 与 SSE 合同已在表格中列出；Go backend 保持本计划之外。
- 验证命令：`cd web && npm run build`、`cd web && npm run test:e2e`、`git diff --check`。
- 删除范围：当前检查未确认有应随本任务删除的废弃前端文件；不为本计划安排无依据删除。
